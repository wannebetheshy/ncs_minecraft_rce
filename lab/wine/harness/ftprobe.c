/*
 * ftprobe: replays the FreeType calls that the Minecraft 26.3 client makes for a
 * TrueType font provider and records where the process heap puts the interpreter
 * context and the point buffer of every face.
 *
 * The library is the stock freetype.dll of lwjgl-freetype 3.4.3, loaded from the
 * directory of this program. It is created with a memory manager that calls
 * HeapAlloc/HeapReAlloc/HeapFree on the process heap exactly like the static C
 * runtime inside that DLL, so every allocation FreeType makes can be logged
 * without changing the heap behaviour. --default-memory runs the same calls with
 * plain FT_Init_FreeType and finds the contexts by scanning memory instead.
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <tlhelp32.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include <ft2build.h>
#include FT_FREETYPE_H
#include FT_MODULE_H
#include FT_SYSTEM_H

#define LOAD_FLAGS   0x400008   /* FT_LOAD_RENDER | FT_LOAD_BITMAP_METRICS_ONLY, as the client */
#define CONTEXT_SIZE 832        /* sizeof (TT_ExecContextRec) of this build */
#define NOISE        0xfff      /* face number of the allocations the harness makes itself */
#define LOG_CAP      (512u << 20)
#define REPORT_CAP   (32u << 20)
#define USER_LIMIT   0x7fffffff0000ull

#define ENTRY(name) static __typeof__(&name) name##_entry;
ENTRY(FT_New_Library)
ENTRY(FT_Add_Default_Modules)
ENTRY(FT_Done_Library)
ENTRY(FT_Init_FreeType)
ENTRY(FT_New_Memory_Face)
ENTRY(FT_Done_Face)
ENTRY(FT_Set_Pixel_Sizes)
ENTRY(FT_Set_Transform)
ENTRY(FT_Get_First_Char)
ENTRY(FT_Get_Next_Char)
ENTRY(FT_Load_Glyph)
#undef ENTRY

enum { STAGE_CREATE = 1, STAGE_PRELOAD, STAGE_F, STAGE_A };

/* Header that Wine's heap keeps in the eight bytes before every block. */
struct heap_block { uint16_t units, tail, base_offset; uint8_t type, flags; };

struct slot { uintptr_t addr; unsigned size, face, stage; unsigned char alive; };
#define SLOT_COUNT (1u << 21)
#define CONTEXT_SLOTS 65536

struct face_info {
    FT_Face face;
    FT_UInt glyph_f, glyph_a;
    unsigned preloads, preload[16];
    uintptr_t points, context;
    unsigned points_block, context_block, points_face, points_stage, context_face, context_stage;
    int points_lfh, context_lfh, points_error;
    int f_error, f_width, f_height, f_points, a_error, a_width, a_height;
};

struct options {
    const char *fonts, *log;
    unsigned faces, churn, churn_max, threads, create_threads, delay_f, delay_a, quiet;
    int default_memory, stride, log_noise;
};

static struct options options = { NULL, "ftprobe.log", 144, 0, 0x2000, 0, 1, 0, 0, 0, 0, 0, 0 };
static HANDLE heap, output;
static FT_Memory memory_rec;
static int tracking;
static __thread unsigned current_face, current_stage;
static char *logbuf, *report;
static size_t loglen, reportlen;
static CRITICAL_SECTION lock;
static volatile LONG stop_threads;
static unsigned cleanup_face = NOISE;
static struct slot slots[SLOT_COUNT];
static uintptr_t context_slots[CONTEXT_SLOTS];
static unsigned context_slot_count;

static char *put_hex(char *out, uint64_t value)
{
    static const char digits[] = "0123456789abcdef";
    char temp[20];
    int count = 0;
    do { temp[count++] = digits[value & 15]; value >>= 4; } while (value);
    while (count) *out++ = temp[--count];
    return out;
}

static char *put_dec(char *out, uint64_t value)
{
    char temp[20];
    int count = 0;
    do { temp[count++] = (char)('0' + value % 10); value /= 10; } while (value);
    while (count) *out++ = temp[--count];
    return out;
}

static char *put_text(char *out, const char *text)
{
    while (*text) *out++ = *text++;
    return out;
}

static char *put_line(char *out, const char *text)
{
    out = put_text(out, text);
    *out++ = '\n';
    return out;
}

static void emit(char *buffer, size_t *length, size_t capacity, const char *line, size_t size)
{
    if (*length + size > capacity) return;
    memcpy(buffer + *length, line, size);
    *length += size;
}

/* The harness keeps its own buffers and never touches the C runtime heap while the replay runs. */
static void *obtain(size_t size)
{
    return VirtualAlloc(NULL, size, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
}

static void say(const char *line, size_t size)
{
    emit(report, &reportlen, REPORT_CAP, line, size);
}

static char *save_log(char *out)
{
    DWORD written = 0;
    HANDLE file;

    out = put_text(out, "LOG_FILE ");
    out = put_text(out, options.log);
    if (!options.log || !logbuf) return put_line(out, " bytes=0");
    file = CreateFileA(options.log, GENERIC_WRITE, FILE_SHARE_READ, NULL, CREATE_ALWAYS, 0, NULL);
    if (file != INVALID_HANDLE_VALUE) {
        if (!WriteFile(file, logbuf, (DWORD)loglen, &written, NULL)) written = 0;
        CloseHandle(file);
    }
    out = put_text(out, " bytes=");
    return put_dec(out, written);
}

static void flush_report(void)
{
    DWORD written;
    WriteFile(output, report, (DWORD)reportlen, &written, NULL);
}

/* Everything below the next two functions runs under `lock`. */
static struct slot *probe(uintptr_t addr)
{
    unsigned index = (unsigned)((addr >> 4) * 0x9e3779b1u) & (SLOT_COUNT - 1);
    while (slots[index].addr != addr && slots[index].alive)
        index = (index + 1) & (SLOT_COUNT - 1);
    return &slots[index];
}

static struct slot *lookup(uintptr_t addr)
{
    struct slot *slot;
    EnterCriticalSection(&lock);
    slot = probe(addr);
    if (slot->addr != addr) slot = NULL;
    LeaveCriticalSection(&lock);
    return slot;
}

static void remember(void *block, unsigned size, unsigned char alive)
{
    struct slot *slot = probe((uintptr_t)block);
    int known = slot->addr == (uintptr_t)block;
    if (!known && size == CONTEXT_SIZE && context_slot_count < CONTEXT_SLOTS)
        context_slots[context_slot_count++] = (uintptr_t)block;
    slot->addr = (uintptr_t)block;
    if (alive || !known) slot->size = size;
    if (alive) { slot->face = current_face; slot->stage = current_stage; }
    slot->alive = alive;
}

/* One line per heap operation: op, old block, block, old size, new size, face, stage, thread. */
static void record(char op, void *block, unsigned size, void *old, unsigned old_size)
{
    char line[128], *out = line;

    if (!tracking || !block) return;
    EnterCriticalSection(&lock);
    if (current_face != NOISE || options.log_noise) {
        *out++ = op;
        *out++ = ' ';
        out = put_hex(out, (uintptr_t)old);
        *out++ = ' ';
        out = put_hex(out, (uintptr_t)block);
        *out++ = ' ';
        out = put_dec(out, old_size);
        *out++ = ' ';
        out = put_dec(out, size);
        *out++ = ' ';
        out = put_dec(out, current_face);
        *out++ = ' ';
        out = put_dec(out, current_stage);
        *out++ = ' ';
        out = put_hex(out, GetCurrentThreadId());
        *out++ = '\n';
        emit(logbuf, &loglen, LOG_CAP, line, out - line);
    }
    if (old) remember(old, old_size, 0);
    remember(block, size, op != 'F');
    LeaveCriticalSection(&lock);
}

/* The static C runtime of the DLL: malloc, free and realloc on the process heap. */
static void *memory_alloc(FT_Memory memory, long size)
{
    void *block = HeapAlloc(heap, 0, size > 0 ? (SIZE_T)size : 1);
    (void)memory;
    record('A', block, (unsigned)size, NULL, 0);
    return block;
}

static void memory_free(FT_Memory memory, void *block)
{
    (void)memory;
    if (!block) return;
    record('F', block, 0, NULL, 0);
    HeapFree(heap, 0, block);
}

static void *memory_realloc(FT_Memory memory, long cur_size, long new_size, void *block)
{
    void *result;
    if (!block) return memory_alloc(memory, new_size);
    if (new_size <= 0) { memory_free(memory, block); return NULL; }
    result = HeapReAlloc(heap, 0, block, (SIZE_T)new_size);
    record('R', result, (unsigned)new_size, block, (unsigned)cur_size);
    return result;
}

static unsigned block_units(void *block)
{
    return ((struct heap_block *)block - 1)->units * 16u;
}

static int block_is_lfh(void *block)
{
    return (((struct heap_block *)block - 1)->flags & 0x80) != 0;
}

static char *describe(char *out, uintptr_t addr)
{
    struct slot *slot = lookup(addr);
    if (!slot) return put_text(out, "none");
    out = put_text(out, slot->alive ? "live:" : "freed:");
    out = put_dec(out, slot->size);
    out = put_text(out, ":face");
    out = put_dec(out, slot->face);
    return put_text(out, slot->stage == STAGE_PRELOAD ? ":stage2" : slot->stage == STAGE_F ? ":stage3" :
                    slot->stage == STAGE_A ? ":stage4" : slot->stage ? ":stage1" : ":noise");
}

static unsigned char *read_font(unsigned index, DWORD *size)
{
    char path[512], *out = path;
    unsigned char *data;
    HANDLE file;
    DWORD got = 0;

    out = put_text(out, options.fonts);
    *out++ = '\\';
    out = put_text(out, "deferred-");
    *out++ = (char)('0' + index / 100);
    *out++ = (char)('0' + index / 100 % 10);
    *out++ = (char)('0' + index % 10);
    out = put_text(out, ".ttf");
    *out = 0;
    file = CreateFileA(path, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, 0, NULL);
    if (file == INVALID_HANDLE_VALUE) return NULL;
    *size = GetFileSize(file, NULL);
    data = obtain(*size);
    if (!ReadFile(file, data, *size, &got, NULL) || got != *size) return NULL;
    CloseHandle(file);
    return data;
}

/* Load a glyph as the client does: once for the glyph info, and a second time when its bitmap is uploaded. */
static int load_glyph(struct face_info *info, FT_UInt glyph, int upload, int *width, int *height, int *points)
{
    FT_GlyphSlot slot = info->face->glyph;
    int error = FT_Load_Glyph_entry(info->face, glyph, LOAD_FLAGS);
    *width = *height = *points = 0;
    if (error || !slot) return error;
    *width = (int)slot->bitmap.width;
    *height = (int)slot->bitmap.rows;
    *points = slot->outline.n_points;
    if (upload && *width > 0 && *height > 0)
        error = FT_Load_Glyph_entry(info->face, glyph, LOAD_FLAGS);
    return error;
}

/* The interpreter context starts with the face, its size object and the memory descriptor. */
static uintptr_t find_context(struct face_info *info)
{
    unsigned i;
    uintptr_t found = 0;
    EnterCriticalSection(&lock);
    for (i = 0; i < context_slot_count && !found; i++) {
        uintptr_t addr = context_slots[i];
        void **block = (void **)addr;
        struct slot *slot = probe(addr);
        if (slot->addr != addr || !slot->alive || slot->size != CONTEXT_SIZE) continue;
        if (block[0] == (void *)info->face && block[1] == (void *)info->face->size &&
            block[2] == (void *)memory_rec) found = addr;
    }
    LeaveCriticalSection(&lock);
    return found;
}

/* Without the log: search the committed memory for a context of every face. */
static void scan_contexts(FT_Library library, struct face_info *faces)
{
    FT_Memory memory = *(FT_Memory *)library;   /* first field of FT_LibraryRec */
    char *address = NULL;
    unsigned i;

    while ((uintptr_t)address < USER_LIMIT) {
        MEMORY_BASIC_INFORMATION mbi;
        char *p, *end;
        if (!VirtualQuery(address, &mbi, sizeof mbi)) break;
        if (mbi.State == MEM_COMMIT && !(mbi.Protect & (PAGE_NOACCESS | PAGE_GUARD)) && mbi.Protect != PAGE_EXECUTE) {
            end = (char *)mbi.BaseAddress + mbi.RegionSize;
            for (p = mbi.BaseAddress; p + 24 <= end; p += 8) {
                void **q = (void **)p;
                if (q[2] != (void *)memory) continue;
                for (i = 0; i < options.faces; i++)
                    if (faces[i].face == q[0] && faces[i].face->size == q[1]) faces[i].context = (uintptr_t)p;
            }
        }
        address = (char *)mbi.BaseAddress + mbi.RegionSize;
    }
}

static int calculators(void)
{
    HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    PROCESSENTRY32W entry;
    DWORD me = GetCurrentProcessId();
    int count = 0, more;

    if (snapshot == INVALID_HANDLE_VALUE) return 0;
    entry.dwSize = sizeof entry;
    for (more = Process32FirstW(snapshot, &entry); more; more = Process32NextW(snapshot, &entry)) {
        static const wchar_t name[] = L"calc.exe";
        char line[96], *out;
        if (entry.th32ParentProcessID != me || lstrcmpiW(entry.szExeFile, (LPCWSTR)name)) continue;
        count++;
        out = put_text(line, "CALCULATOR_PROCESS pid=");
        out = put_dec(out, entry.th32ProcessID);
        out = put_text(out, " parent=ftprobe.exe(");
        out = put_dec(out, me);
        out = put_text(out, ")\n");
        say(line, out - line);
    }
    CloseHandle(snapshot);
    return count;
}

static uint32_t random_step(uint32_t *state)
{
    return *state = *state * 1664525u + 1013904223u;
}

/* Allocation noise on the process heap, standing in for the other users of the heap in the client process. */
static void churn(unsigned count, unsigned max_size, uint32_t state)
{
    void *live[48] = { 0 };
    unsigned i, index;

    current_face = NOISE;
    current_stage = 0;
    for (i = 0; i < count; i++) {
        index = random_step(&state) % 48;
        if (live[index]) { memory_free(NULL, live[index]); live[index] = NULL; }
        else live[index] = memory_alloc(NULL, 16 + random_step(&state) % (max_size ? max_size : 1));
    }
    for (i = 0; i < 48; i++)
        memory_free(NULL, live[i]);
}

static DWORD WINAPI noise_thread(void *argument)
{
    (void)argument;
    while (!stop_threads) {
        churn(4096, options.churn_max, (uint32_t)GetCurrentThreadId() * 2654435761u);
        Sleep(1);
    }
    return 0;
}

static char *strides(char *out, const uintptr_t *addresses, unsigned count)
{
    unsigned i, run;
    for (i = 1; i < count; i++) {
        uintptr_t gap = addresses[i] - addresses[i - 1];
        for (run = 1; i + run < count && addresses[i + run] - addresses[i + run - 1] == gap; run++) { }
        *out++ = ' ';
        out = put_hex(out, gap);
        if (run > 1) { *out++ = 'x'; out = put_dec(out, run); }
        i += run - 1;
    }
    return out;
}

static void stride_round(const char *label, const uintptr_t *addresses, unsigned count)
{
    char line[4096], *out = line;
    unsigned i, lfh = 0;

    for (i = 0; i < count; i++) lfh += block_is_lfh((void *)addresses[i]) != 0;
    out = put_text(out, "STRIDE ");
    out = put_text(out, label);
    out = put_text(out, " block=0x");
    out = put_hex(out, block_units((void *)addresses[0]));
    out = put_text(out, " lfh=");
    out = put_dec(out, lfh);
    out = put_text(out, "/");
    out = put_dec(out, count);
    out = put_text(out, " gaps:");
    out = strides(out, addresses, count);
    *out++ = '\n';
    say(line, out - line);
}

/* Sizes of consecutive 832-byte blocks: on a quiet heap, while 300 are held, and after churn. */
static void stride_test(void)
{
    enum { MANY = 300, SHOW = 40 };
    static uintptr_t addresses[MANY];
    unsigned i;

    current_face = NOISE;
    for (i = 0; i < MANY; i++) addresses[i] = (uintptr_t)memory_alloc(NULL, 0x340);
    stride_round("first-40-of-300-held", addresses, SHOW);
    for (i = 0; i < MANY; i++) memory_free(NULL, (void *)addresses[i]);
    for (i = 0; i < SHOW; i++) addresses[i] = (uintptr_t)memory_alloc(NULL, 0x340);
    stride_round("40-after-release", addresses, SHOW);
    for (i = 0; i < SHOW; i++) memory_free(NULL, (void *)addresses[i]);
    churn(20000, 0x2000, 12345);
    for (i = 0; i < SHOW; i++) addresses[i] = (uintptr_t)memory_alloc(NULL, 0x340);
    stride_round("40-after-churn", addresses, SHOW);
    for (i = 0; i < SHOW; i++) memory_free(NULL, (void *)addresses[i]);
}

static int create_face(FT_Library library, struct face_info *info, unsigned index, unsigned char *data, DWORD size)
{
    FT_Vector delta = { 0, 0 };
    FT_UInt glyph = 0;
    FT_ULong codepoint;
    int error;

    current_face = index;
    current_stage = STAGE_CREATE;
    error = FT_New_Memory_Face_entry(library, data, (FT_Long)size, 0, &info->face);
    if (!error) error = FT_Set_Pixel_Sizes_entry(info->face, 1, 1);
    if (error) return error;
    FT_Set_Transform_entry(info->face, NULL, &delta);
    /* At a pack reload the client asks this provider only for the characters the space
     * provider before it does not carry; A, F and G have a space advance of 64. */
    for (codepoint = FT_Get_First_Char_entry(info->face, &glyph); glyph;
         codepoint = FT_Get_Next_Char_entry(info->face, codepoint, &glyph)) {
        if (codepoint == 'F') info->glyph_f = glyph;
        else if (codepoint == 'A') info->glyph_a = glyph;
        else if (codepoint != 'G' && info->preloads < 16) info->preload[info->preloads++] = glyph;
    }
    return 0;
}

static DWORD WINAPI create_faces(void *argument)
{
    struct face_info *faces = ((void **)argument)[0];
    FT_Library library = ((void **)argument)[1];
    unsigned char **fonts = ((void **)argument)[2];
    DWORD *sizes = ((void **)argument)[3];
    unsigned thread = (unsigned)(uintptr_t)((void **)argument)[4], i;

    for (i = thread; i < options.faces; i += options.create_threads)
        faces[i].points_error = create_face(library, faces + i, i, fonts[i], sizes[i]);
    return 0;
}

static void measure(struct face_info *info)
{
    FT_Outline *outline = &info->face->glyph->outline;
    struct slot *slot;

    if (!outline->points) return;
    info->points = (uintptr_t)outline->points;
    info->points_block = block_units(outline->points);
    info->points_lfh = block_is_lfh(outline->points);
    if ((slot = lookup(info->points))) { info->points_face = slot->face; info->points_stage = slot->stage; }
    info->context = tracking ? find_context(info) : 0;
    if (!info->context) return;
    info->context_block = block_units((void *)info->context);
    info->context_lfh = block_is_lfh((void *)info->context);
    if ((slot = lookup(info->context))) { info->context_face = slot->face; info->context_stage = slot->stage; }
}

/* After the replay: every block FreeType still holds must carry the header of a used block. */
static void heap_check(struct face_info *faces)
{
    char line[160], *out;
    unsigned i, live = 0, bad = 0, intact = 0;

    EnterCriticalSection(&lock);
    for (i = 0; i < SLOT_COUNT; i++) {
        struct heap_block *header;
        if (!slots[i].alive || slots[i].face == NOISE) continue;
        live++;
        header = (struct heap_block *)slots[i].addr - 1;
        if (header->type != 'u' || header->units * 16u < slots[i].size + 8) {
            if (bad < 5) {
                out = put_text(line, "BLOCK_BAD addr=0x");
                out = put_hex(out, slots[i].addr);
                out = put_text(out, " size=");
                out = put_dec(out, slots[i].size);
                out = put_text(out, " face=");
                out = put_dec(out, slots[i].face);
                out = put_text(out, " header_type=");
                out = put_dec(out, header->type);
                out = put_text(out, " header_block=0x");
                out = put_hex(out, header->units * 16u);
                out = put_line(out, "");
                say(line, out - line);
            }
            bad++;
        }
    }
    LeaveCriticalSection(&lock);
    for (i = 0; i < options.faces; i++)
        intact += faces[i].face && faces[i].face->driver && faces[i].face->internal && faces[i].face->glyph;
    out = put_text(line, "HEAP_CHECK freetype_blocks_live=");
    out = put_dec(out, live);
    out = put_text(out, " blocks_bad=");
    out = put_dec(out, bad);
    out = put_text(out, " faces_intact=");
    out = put_dec(out, intact);
    out = put_line(out, "");
    say(line, out - line);
}

static int64_t delta_of(const struct face_info *info)
{
    return info->context ? (int64_t)info->context - (int64_t)info->points : 0;
}

static void statistics(struct face_info *faces)
{
    int64_t *deltas = obtain(options.faces * sizeof *deltas);
    char line[4096], *out;
    unsigned i, run, found = 0, exact = 0, below = 0, below_next = 0, points_lfh = 0, context_lfh = 0;

    for (i = 0; i < options.faces; i++) {
        int64_t value;
        points_lfh += faces[i].points_lfh;
        context_lfh += faces[i].context_lfh;
        if (!faces[i].context) continue;          /* nothing found for this face: not a placement */
        value = (int64_t)faces[i].context - (int64_t)faces[i].points;
        deltas[found++] = value;
        exact += value == 0x350;
        below += value < 0;
        below_next += value == -0x360;
    }
    for (i = 1; i < found; i++) {                 /* insertion sort of the deltas */
        int64_t value = deltas[i];
        unsigned j = i;
        while (j && deltas[j - 1] > value) { deltas[j] = deltas[j - 1]; j--; }
        deltas[j] = value;
    }
    out = put_text(line, "SUMMARY faces=");
    out = put_dec(out, options.faces);
    out = put_text(out, " context_found=");
    out = put_dec(out, found);
    out = put_text(out, " context_eq_P_plus_0x350=");
    out = put_dec(out, exact);
    out = put_text(out, " context_below_P=");
    out = put_dec(out, below);
    out = put_text(out, " context_eq_P_minus_0x360=");
    out = put_dec(out, below_next);
    out = put_text(out, " points_in_lfh=");
    out = put_dec(out, points_lfh);
    out = put_text(out, " context_in_lfh=");
    out = put_dec(out, context_lfh);
    out = put_text(out, " deltas:");
    for (i = 0; i < found; i += run) {
        for (run = 1; i + run < found && deltas[i + run] == deltas[i]; run++) { }
        *out++ = ' ';
        if (deltas[i] >= 0) *out++ = '+';
        out = put_hex(out, deltas[i] < 0 ? (uint64_t)(-deltas[i]) : (uint64_t)deltas[i]);
        if (deltas[i] < 0) out = put_text(out, "(below P)");
        *out++ = 'x';
        out = put_dec(out, run);
    }
    out = put_line(out, "");
    say(line, out - line);
}

static LONG WINAPI on_exception(EXCEPTION_POINTERS *info)
{
    char line[128], *out = line;
    DWORD code = info->ExceptionRecord->ExceptionCode;

    if (code == EXCEPTION_BREAKPOINT || code == EXCEPTION_SINGLE_STEP) return EXCEPTION_CONTINUE_SEARCH;
    save_log(out);
    *out++ = '\n';
    say(line, out - line);
    out = put_text(line, "UNHANDLED_EXCEPTION code=0x");
    out = put_hex(out, code);
    out = put_text(out, " address=0x");
    out = put_hex(out, (uintptr_t)info->ExceptionRecord->ExceptionAddress);
    out = put_text(out, " cleanup_face=");
    out = put_dec(out, cleanup_face);
    out = put_text(out, " freetype_base=0x");
    out = put_hex(out, (uintptr_t)GetModuleHandleA("freetype.dll"));
    out = put_text(out, " face=");
    out = put_dec(out, current_face);
    out = put_text(out, " stage=");
    out = put_dec(out, current_stage);
    if (code == EXCEPTION_ACCESS_VIOLATION && info->ExceptionRecord->NumberParameters >= 2) {
        out = put_text(out, " access=");
        out = put_dec(out, info->ExceptionRecord->ExceptionInformation[0]);
        out = put_text(out, " address=0x");
        out = put_hex(out, (uintptr_t)info->ExceptionRecord->ExceptionInformation[1]);
    }
    out = put_line(out, "");
    say(line, out - line);
    flush_report();
    TerminateProcess(GetCurrentProcess(), 3);
    return EXCEPTION_EXECUTE_HANDLER;
}

static unsigned number(const char *text, unsigned fallback)
{
    unsigned value = 0, base = 10;
    if (!*text) return fallback;
    if (text[0] == '0' && (text[1] == 'x' || text[1] == 'X')) { base = 16; text += 2; }
    for (; *text; text++) {
        unsigned digit = (unsigned)*text - '0';
        if (digit < 10) value = value * base + digit;
        else if (base == 16 && (unsigned)(*text | 0x20) - 'a' < 6) value = value * base + ((*text | 0x20) - 'a') + 10;
        else break;
    }
    return value;
}

int main(int argc, char **argv)
{
    struct face_info *faces;
    unsigned char **fonts;
    DWORD *sizes;
    FT_Library library = NULL;
    HMODULE module;
    char line[4096], *out = line;
    unsigned i, failed = 0, preloaded = 0, errors = 0, f_uploads = 0, a_uploads = 0;
    int width, height, points, result = 0;
    void **arguments, *argument_blocks[5 * 16];

    output = GetStdHandle(STD_OUTPUT_HANDLE);
    heap = GetProcessHeap();
    InitializeCriticalSection(&lock);
    logbuf = obtain(LOG_CAP);
    report = obtain(REPORT_CAP);
    SetUnhandledExceptionFilter(on_exception);

#define RESOLVE(name)                                                                            \
    name##_entry = (__typeof__(&name))(void *)GetProcAddress(module, #name);                     \
    if (!name##_entry) { out = put_line(out, "MISSING_EXPORT " #name); say(line, out - line); failed++; }
    module = LoadLibraryA("freetype.dll");
    if (module) {
        RESOLVE(FT_New_Library)
        RESOLVE(FT_Add_Default_Modules)
        RESOLVE(FT_Done_Library)
        RESOLVE(FT_Init_FreeType)
        RESOLVE(FT_New_Memory_Face)
        RESOLVE(FT_Done_Face)
        RESOLVE(FT_Set_Pixel_Sizes)
        RESOLVE(FT_Set_Transform)
        RESOLVE(FT_Get_First_Char)
        RESOLVE(FT_Get_Next_Char)
        RESOLVE(FT_Load_Glyph)
    } else { out = put_line(out, "MISSING_DLL freetype.dll (put the stock lwjgl-freetype 3.4.3 DLL next to ftprobe.exe)"); say(line, out - line); failed++; }
#undef RESOLVE
    for (i = 1; i < (unsigned)argc && !failed; i++) {
        const char *argument = argv[i];
        if (!strcmp(argument, "--fonts")) options.fonts = argv[++i];
        else if (!strcmp(argument, "--log")) options.log = argv[++i];
        else if (!strcmp(argument, "--faces")) options.faces = number(argv[++i], 144);
        else if (!strcmp(argument, "--churn")) options.churn = number(argv[++i], 0);
        else if (!strcmp(argument, "--churn-max")) options.churn_max = number(argv[++i], 0x2000);
        else if (!strcmp(argument, "--threads")) options.threads = number(argv[++i], 0);
        else if (!strcmp(argument, "--create-threads")) options.create_threads = number(argv[++i], 1);
        else if (!strcmp(argument, "--delay-f")) options.delay_f = number(argv[++i], 0);
        else if (!strcmp(argument, "--delay-a")) options.delay_a = number(argv[++i], 0);
        else if (!strcmp(argument, "--quiet")) options.quiet = number(argv[++i], 0);
        else if (!strcmp(argument, "--default-memory")) options.default_memory = 1;
        else if (!strcmp(argument, "--stride")) options.stride = 1;
        else if (!strcmp(argument, "--log-noise")) options.log_noise = 1;
    }
    if (options.faces > 144) options.faces = 144;
    if (!options.create_threads) options.create_threads = 1;
    if (!options.stride && !options.fonts) {
        out = put_line(line, "USAGE ftprobe.exe --fonts DIR [--log FILE] [--faces N] [--churn N] [--threads N] "
                             "[--default-memory] [--delay-f MS] [--quiet MS] [--delay-a MS], or --stride for the block size");
        say(line, out - line);
        failed++;
    }
    out = put_text(line, "FTPROBE faces=");
    out = put_dec(out, options.faces);
    out = put_text(out, " default_memory=");
    out = put_dec(out, options.default_memory);
    out = put_text(out, " churn=");
    out = put_dec(out, options.churn);
    out = put_text(out, " threads=");
    out = put_dec(out, options.threads);
    out = put_text(out, " create_threads=");
    out = put_dec(out, options.create_threads);
    out = put_text(out, " delay_f_ms=");
    out = put_dec(out, options.delay_f);
    out = put_text(out, " delay_a_ms=");
    out = put_dec(out, options.delay_a);
    out = put_text(out, " quiet_ms=");
    out = put_dec(out, options.quiet);
    out = put_line(out, "");
    say(line, out - line);
    tracking = !options.default_memory;

    if (failed) { flush_report(); return 2; }
    if (options.stride) {
        stride_test();
        flush_report();
        return 0;
    }

    fonts = obtain(options.faces * sizeof *fonts);
    sizes = obtain(options.faces * sizeof *sizes);
    faces = obtain(options.faces * sizeof *faces);
    for (i = 0; i < options.faces; i++)
        if (!(fonts[i] = read_font(i, sizes + i))) { out = put_line(out, "MISSING_FONT"); say(line, out - line); failed++; }
    if (failed) { flush_report(); return 2; }

    if (options.churn) churn(options.churn, options.churn_max, 777);
    if (options.default_memory) {
        if ((errors = FT_Init_FreeType_entry(&library))) errors = 1;
    } else {
        /* As FT_Init_FreeType does: the memory descriptor comes from the same heap. */
        memory_rec = HeapAlloc(heap, 0, sizeof *memory_rec);
        memory_rec->user = NULL;
        memory_rec->alloc = memory_alloc;
        memory_rec->realloc = memory_realloc;
        memory_rec->free = memory_free;
        errors = FT_New_Library_entry(memory_rec, &library);
        if (!errors) FT_Add_Default_Modules_entry(library);
    }
    if (errors) { out = put_line(out, "LIBRARY_ERROR"); say(line, out - line); flush_report(); return 2; }

    for (i = 0; i < options.threads; i++) CreateThread(NULL, 0, noise_thread, NULL, 0, NULL);
    for (i = 0; i < 16 && i < options.create_threads; i++) {
        arguments = argument_blocks + 5 * i;
        arguments[0] = faces; arguments[1] = library; arguments[2] = fonts; arguments[3] = sizes;
        arguments[4] = (void *)(uintptr_t)i;
    }
    if (options.create_threads > 1) {
        HANDLE *workers = obtain(options.create_threads * sizeof *workers);
        for (i = 1; i < options.create_threads; i++)
            workers[i] = CreateThread(NULL, 0, create_faces, argument_blocks + 5 * i, 0, NULL);
        create_faces(argument_blocks);
        for (i = 1; i < options.create_threads; i++) WaitForSingleObject(workers[i], INFINITE);
    } else create_faces(argument_blocks);

    for (i = 0; i < options.faces; i++) {
        if (!faces[i].points_error) continue;
        out = put_text(line, "CREATE_FAIL face=");
        out = put_dec(out, i);
        out = put_line(out, "");
        say(line, out - line);
        faces[i].face = NULL;
    }
    /* Pack reload: every font is asked for the characters the earlier providers do not carry. */
    for (i = 0; i < options.faces; i++) {
        unsigned k;
        current_face = i;
        current_stage = STAGE_PRELOAD;
        for (k = 0; k < faces[i].preloads; k++) {
            errors |= load_glyph(faces + i, faces[i].preload[k], 0, &width, &height, &points);
            preloaded++;
        }
    }
    /* Actionbar "F" on faces 000..143, a quiet period, then "A" on faces 000..143. */
    for (i = 0; i < options.faces; i++) {
        current_face = i;
        current_stage = STAGE_F;
        faces[i].f_error = load_glyph(faces + i, faces[i].glyph_f, 1, &width, &height, &points);
        faces[i].f_width = width; faces[i].f_height = height; faces[i].f_points = points;
        f_uploads += width > 0 && height > 0;
        measure(faces + i);
        if (options.delay_f) Sleep(options.delay_f);
    }
    if (calculators()) result = 1;
    if (options.quiet) Sleep(options.quiet);
    for (i = 0; i < options.faces && !result; i++) {
        if (!faces[i].face) continue;
        current_face = i;
        current_stage = STAGE_A;
        faces[i].a_error = load_glyph(faces + i, faces[i].glyph_a, 1, &width, &height, &points);
        faces[i].a_width = width; faces[i].a_height = height;
        a_uploads += width > 0 && height > 0;
        if (calculators()) result = 1;
        if (options.delay_a) Sleep(options.delay_a);
    }
    stop_threads = 1;
    Sleep(50);
    if (!tracking) scan_contexts(library, faces);
    for (i = 0; i < options.faces; i++) {
        if (!faces[i].context) continue;
        faces[i].context_block = block_units((void *)faces[i].context);
        faces[i].context_lfh = block_is_lfh((void *)faces[i].context);
    }
    for (i = 0; i < options.faces; i++) {
        struct face_info *info = faces + i;
        int64_t delta = delta_of(info);
        out = put_text(line, "FACE ");
        out = put_dec(out, i);
        out = put_text(out, " P=0x");
        out = put_hex(out, info->points);
        out = put_text(out, " points_block=0x");
        out = put_hex(out, info->points_block);
        out = put_text(out, info->points_lfh ? " lfh" : " backend");
        out = put_text(out, " of=face");
        out = put_dec(out, info->points_face);
        out = put_text(out, "/stage");
        out = put_dec(out, info->points_stage);
        out = put_text(out, " C=0x");
        out = put_hex(out, info->context);
        out = put_text(out, " context_block=0x");
        out = put_hex(out, info->context_block);
        out = put_text(out, info->context_lfh ? " lfh" : " backend");
        out = put_text(out, " from=face");
        out = put_dec(out, info->context_face);
        out = put_text(out, "/stage");
        out = put_dec(out, info->context_stage);
        out = put_text(out, " delta=");
        if (delta < 0) *out++ = '-';
        out = put_hex(out, delta < 0 ? (uint64_t)-delta : (uint64_t)delta);
        out = put_text(out, " at+0x350=");
        out = describe(out, info->points + 0x350);
        out = put_text(out, " at+0x360=");
        out = describe(out, info->points + 0x360);
        out = put_text(out, " F(error=");
        out = put_dec(out, faces[i].f_error);
        out = put_text(out, " bitmap=");
        out = put_dec(out, faces[i].f_width);
        *out++ = 'x';
        out = put_dec(out, faces[i].f_height);
        out = put_text(out, " points=");
        out = put_dec(out, faces[i].f_points);
        out = put_text(out, ") A(error=");
        out = put_dec(out, faces[i].a_error);
        out = put_line(out, ")");
        say(line, out - line);
    }
    out = put_text(line, "COUNTS preloaded_glyphs=");
    out = put_dec(out, preloaded);
    out = put_text(out, " f_uploads=");
    out = put_dec(out, f_uploads);
    out = put_text(out, " a_uploads=");
    out = put_dec(out, a_uploads);
    out = put_text(out, " calculator_processes=");
    out = put_dec(out, calculators());
    out = put_line(out, "");
    say(line, out - line);
    statistics(faces);
    heap_check(faces);
    out = put_line(save_log(out), "");
    say(line, out - line);
    flush_report();

    for (i = 0; i < options.faces; i++) {
        if (!faces[i].face || !faces[i].face->internal) continue;
        cleanup_face = i;
        FT_Done_Face_entry(faces[i].face);
    }
    FT_Done_Library_entry(library);
    if (memory_rec && !options.default_memory) HeapFree(heap, 0, memory_rec);
    return result;
}

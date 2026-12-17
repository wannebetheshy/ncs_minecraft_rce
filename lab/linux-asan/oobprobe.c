/* oobprobe.c
 *
 * Replay of the FreeType calls that the Minecraft 26.3 client makes for the TrueType
 * font providers of a resource pack. Built against an instrumented FreeType, it lets
 * the sanitizer report what the font bytecode does to the memory of the process.
 *
 *     oobprobe FONTS_DIR [FACE_COUNT]
 *
 * FONTS_DIR holds deferred-000.ttf .. deferred-<FACE_COUNT - 1>.ttf of a pack with
 * the layout of the minecraft2shell pack (default: 144 faces). The fonts are read as
 * they are; nothing is changed in them.
 */
#include <stdio.h>
#include <stdlib.h>

#include <ft2build.h>
#include FT_FREETYPE_H

/* What the client passes to FT_Load_Glyph: FT_LOAD_RENDER | FT_LOAD_BITMAP_METRICS_ONLY.
 * Hinting stays on, so the instructions of the font run. */
#define LOAD_FLAGS 0x400008

struct font {
    FT_Byte *data;
    FT_Face face;
    unsigned long glyphs;
};

static FT_Byte *read_file(const char *path, FT_Long *size)
{
    FILE *file = fopen(path, "rb");
    FT_Byte *data;
    long length;

    if (!file) return NULL;
    if (fseek(file, 0, SEEK_END) || (length = ftell(file)) <= 0 || fseek(file, 0, SEEK_SET)) {
        fclose(file);
        return NULL;
    }
    data = malloc((size_t)length);
    if (!data || fread(data, 1, (size_t)length, file) != (size_t)length) {
        free(data);
        fclose(file);
        return NULL;
    }
    fclose(file);
    *size = length;
    return data;
}

/* One displayed glyph of the client: TrueTypeGlyphProvider.loadGlyph reads the glyph
 * information, NativeImage.copyFromFont loads it again for the upload into the atlas. */
static int load(struct font *font, int index, char stage, unsigned long codepoint)
{
    FT_UInt glyph = FT_Get_Char_Index(font->face, codepoint);
    int error;

    if (!glyph) return 0;               /* the font has no such character */
    printf("LOAD face=%d stage=%c codepoint=%04lX glyph=%u\n", index, stage, codepoint, glyph);
    fflush(stdout);
    error = FT_Load_Glyph(font->face, glyph, LOAD_FLAGS);
    if (!error) error = FT_Load_Glyph(font->face, glyph, LOAD_FLAGS);
    if (error)
        printf("RESULT face=%d stage=%c error=%d\n", index, stage, error);
    else
        printf("RESULT face=%d stage=%c error=0 bitmap=%ux%u\n", index, stage,
               font->face->glyph->bitmap.width, font->face->glyph->bitmap.rows);
    fflush(stdout);
    return error;
}

int main(int argc, char **argv)
{
    const char *directory = argc > 1 ? argv[1] : NULL;
    int count = argc > 2 ? atoi(argv[2]) : 144;
    struct font *fonts;
    FT_Library library;
    FT_Vector shift = { 0, 0 };
    FT_Error error;
    char path[4096];
    int i, failures = 0;

    if (!directory || count < 1 || count > 100000) {
        fprintf(stderr, "usage: oobprobe FONTS_DIR [FACE_COUNT]\n");
        return 2;
    }
    if (FT_Init_FreeType(&library)) {
        fprintf(stderr, "cannot initialise FreeType\n");
        return 2;
    }
    printf("FREETYPE version=%d.%d.%d sizeof(FT_Pos)=%zu sizeof(FT_Vector)=%zu faces=%d\n",
           FREETYPE_MAJOR, FREETYPE_MINOR, FREETYPE_PATCH, sizeof(FT_Pos), sizeof(FT_Vector), count);

    fonts = calloc((size_t)count, sizeof *fonts);
    if (!fonts) return 2;

    /* The provider of one font: a face for the font file, the pixel size of the
     * definition (size 1.0 with oversample 1.0), the shift, and a pass over the character map. */
    for (i = 0; i < count; i++) {
        FT_UInt glyph;
        FT_ULong codepoint;
        FT_Long size;

        snprintf(path, sizeof path, "%s/deferred-%03d.ttf", directory, i);
        fonts[i].data = read_file(path, &size);
        if (!fonts[i].data) {
            printf("MISSING face=%d file=%s\n", i, path);
            failures++;
            continue;
        }
        error = FT_New_Memory_Face(library, fonts[i].data, size, 0, &fonts[i].face);
        if (!error) error = FT_Set_Pixel_Sizes(fonts[i].face, 1, 1);
        if (error) {
            printf("FACE_FAILED face=%d error=%d\n", i, error);
            failures++;
            continue;
        }
        FT_Set_Transform(fonts[i].face, NULL, &shift);
        codepoint = FT_Get_First_Char(fonts[i].face, &glyph);
        while (glyph) {
            fonts[i].glyphs++;
            codepoint = FT_Get_Next_Char(fonts[i].face, codepoint, &glyph);
        }
    }
    fflush(stdout);

    /* Pack reload: the characters that the space provider before the ttf provider does not carry. */
    for (i = 0; i < count; i++)
        if (fonts[i].face && load(&fonts[i], i, '@', '@')) failures++;

    /* Trigger phase F, then, after the quiet period of the sender, phase A. */
    for (i = 0; i < count; i++)
        if (fonts[i].face && load(&fonts[i], i, 'F', 'F')) failures++;
    for (i = 0; i < count; i++)
        if (fonts[i].face && load(&fonts[i], i, 'A', 'A')) failures++;

    printf("SUMMARY faces=%d load_failures=%d\n", count, failures);
    fflush(stdout);

    for (i = 0; i < count; i++) {
        if (fonts[i].face) FT_Done_Face(fonts[i].face);
        free(fonts[i].data);
    }
    free(fonts);
    FT_Done_FreeType(library);
    return 0;
}

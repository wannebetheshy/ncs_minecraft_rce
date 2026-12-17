#include <windows.h>
#include <tlhelp32.h>
#include <wchar.h>

/* Stand-in for Windows Calculator in the Wine lab: reports which process started it. */

static void lookup(DWORD pid, DWORD *parent, wchar_t *name, DWORD size)
{
    HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    PROCESSENTRY32W entry;
    entry.dwSize = sizeof(entry);
    if (Process32FirstW(snapshot, &entry)) {
        do {
            if (parent && entry.th32ProcessID == pid)
                *parent = entry.th32ParentProcessID;
            if (name && entry.th32ProcessID == pid)
                wcsncpy(name, entry.szExeFile, size - 1);
        } while (Process32NextW(snapshot, &entry));
    }
    CloseHandle(snapshot);
}

int wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR command, int show)
{
    DWORD me = GetCurrentProcessId(), parent = 0;
    wchar_t parent_name[MAX_PATH] = L"?";
    wchar_t text[2048];
    SYSTEMTIME now;

    lookup(me, &parent, NULL, 0);
    lookup(parent, NULL, parent_name, MAX_PATH);
    GetLocalTime(&now);

    swprintf(text, 2048,
             L"This process was started with WinExec(\"calc.exe\") by code that was\n"
             L"running inside the Minecraft client.\n\n"
             L"Started by:  %s (PID %lu)\n"
             L"calc.exe:    PID %lu\n"
             L"Time:        %02u:%02u:%02u\n\n"
             L"Wine ships no Calculator, so calc.exe in this lab is this stand-in.",
             parent_name, parent, me, now.wHour, now.wMinute, now.wSecond);

    MessageBoxW(NULL, text, L"calc.exe", MB_OK | MB_ICONWARNING);
    return 0;
}

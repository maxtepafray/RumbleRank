/* Small GUI entry point. Python and the app live beside this executable. */
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#include <windows.h>
#include <wchar.h>
#include <stdlib.h>

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR args, int show) {
    (void)instance; (void)previous; (void)show;
    wchar_t directory[32768], python[32768];
    DWORD length = GetModuleFileNameW(NULL, directory, 32768);
    if (!length || length >= 32768) goto failed;
    wchar_t *slash = wcsrchr(directory, L'\\');
    if (!slash) goto failed;
    *slash = L'\0';
    if (swprintf(python, 32768, L"%ls\\python\\pythonw.exe", directory) < 0) goto failed;
    size_t size = wcslen(python) + wcslen(args) + 64;
    if (size > 32767) goto failed;
    wchar_t *command = calloc(size, sizeof(wchar_t));
    if (!command) goto failed;
    swprintf(command, size, L"\"%ls\" -m rumble_rank.windows_launcher %ls", python, args);
    STARTUPINFOW startup = {0};
    PROCESS_INFORMATION process = {0};
    startup.cb = sizeof(startup);
    BOOL opened = CreateProcessW(python, command, NULL, NULL, FALSE, 0, NULL,
                                 directory, &startup, &process);
    free(command);
    if (!opened) goto failed;
    CloseHandle(process.hThread);
    /* Also makes --stop synchronous for upgrades and uninstallation. */
    WaitForSingleObject(process.hProcess, INFINITE);
    DWORD result = 1;
    GetExitCodeProcess(process.hProcess, &result);
    CloseHandle(process.hProcess);
    return (int)result;
failed:
    MessageBoxW(NULL, L"Rumble Rank could not start. Reinstall the app, or extract the entire portable ZIP before opening RumbleRank.exe.",
                L"Rumble Rank", MB_OK | MB_ICONERROR);
    return 1;
}

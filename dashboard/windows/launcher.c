/* TraderDash.exe: starts the bundled Python with app\launch.py in this console window.
   Build (Linux): x86_64-w64-mingw32-gcc -municode -O2 -s launcher.c icon.o -o TraderDash.exe */
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#include <windows.h>
#include <wchar.h>

#define BUF 4096

int wmain(void) {
    wchar_t dir[BUF], py[BUF], script[BUF], cmd[3 * BUF];
    DWORD n = GetModuleFileNameW(NULL, dir, BUF);
    if (n == 0 || n >= BUF) return 1;
    wchar_t *slash = wcsrchr(dir, L'\\');
    if (slash) *slash = 0;

    wcscpy(py, dir); wcscat(py, L"\\python\\python.exe");
    wcscpy(script, dir); wcscat(script, L"\\app\\launch.py");
    if (GetFileAttributesW(py) == INVALID_FILE_ATTRIBUTES || GetFileAttributesW(script) == INVALID_FILE_ATTRIBUTES) {
        MessageBoxW(NULL,
                    L"Please unzip the whole TraderDash folder first:\n"
                    L"right-click the downloaded zip, choose Extract All, then open TraderDash.exe inside the new folder.",
                    L"TraderDash", MB_ICONWARNING | MB_OK);
        return 1;
    }
    /* -I: ignore any other Python installed on this PC and its settings */
    wcscpy(cmd, L"\""); wcscat(cmd, py); wcscat(cmd, L"\" -I \""); wcscat(cmd, script); wcscat(cmd, L"\"");

    SetConsoleTitleW(L"TraderDash - keep this window open");
    SetConsoleCtrlHandler(NULL, TRUE); /* Ctrl+C stops Python cleanly; this small starter just waits for it */

    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof si);
    si.cb = sizeof si;
    ZeroMemory(&pi, sizeof pi);
    if (!CreateProcessW(py, cmd, NULL, NULL, FALSE, 0, NULL, dir, &si, &pi)) {
        MessageBoxW(NULL, L"TraderDash could not start its Python. Try unzipping the folder again.", L"TraderDash", MB_ICONERROR | MB_OK);
        return 1;
    }
    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD code = 0;
    GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hProcess);
    CloseHandle(pi.hThread);
    return (int)code;
}

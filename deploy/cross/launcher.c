// A GUI host for the private, application-local CPython runtime.
// Py_Main sees the actual executable path and no user-provided interpreter flags.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>
#include <wchar.h>
#include <stdlib.h>

typedef int (__cdecl *PythonMain)(int, wchar_t **);

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR command, int show) {
    static wchar_t executable[32768];
    const DWORD capacity = sizeof(executable) / sizeof(wchar_t);
    DWORD length = GetModuleFileNameW(NULL, executable, capacity);
    if (!length || length >= capacity ||
        !SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_DEFAULT_DIRS)) return 2;
    HMODULE python = LoadLibraryExW(L"python312.dll", NULL,
                                   LOAD_LIBRARY_SEARCH_APPLICATION_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32);
    PythonMain run = python ? (PythonMain)GetProcAddress(python, "Py_Main") : NULL;
    if (!run) {
        MessageBoxW(NULL, L"Could not load the bundled Python runtime. Please repair the installation.",
                    L"Auto Magic", MB_ICONERROR);
        return 3;
    }
    int count = 0;
    LPWSTR *original = CommandLineToArgvW(GetCommandLineW(), &count);
    if (!original || count < 1) return 4;
    wchar_t **args = calloc((size_t)count + 5, sizeof(*args));
    if (!args) return 5;
    args[0] = executable;
    args[1] = L"-I";
    args[2] = L"-B";
    args[3] = L"-c";
    args[4] = L"import automagic_entry; raise SystemExit(automagic_entry.run())";
    for (int i = 1; i < count; ++i) args[i + 4] = original[i];
    int result = run(count + 4, args);
    free(args);
    LocalFree(original);
    return result;
}

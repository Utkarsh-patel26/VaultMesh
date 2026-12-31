// Small marks on file icons in Explorer: kept on this computer, being sent, conflict.
//
// Explorer loads this and calls IsMemberOf for every icon it draws, so the rule is: never wait, never fail loudly. Only paths on drive letters
// that the app has written to HKCU\Software\VaultMesh\Icons are asked about, through a named pipe, for at most WAIT ms in all. When the app
// does not answer, nobody asks again for REST ms. There are no threads, and nothing is kept but a few recent answers.

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <shlobj.h>
#include <new>

static const DWORD WAIT = 40, REST = 5000, FRESH = 2000;
#ifdef TRIAL  // for tests next to a running app
static const wchar_t PIPE[] = L"\\\\.\\pipe\\VaultMesh.Trial.";
static const wchar_t KEY[] = L"Software\\VaultMesh\\Trial";
#else
static const wchar_t PIPE[] = L"\\\\.\\pipe\\VaultMesh.Icons.";
static const wchar_t KEY[] = L"Software\\VaultMesh\\Icons";
#endif
static const wchar_t SLOTS[] = L"SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Explorer\\ShellIconOverlayIdentifiers\\";
static const wchar_t APPROVED[] = L"SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Shell Extensions\\Approved";

struct Kind { CLSID id; const wchar_t *text, *slot, *title; char sign; int icon, priority; };
static const Kind KINDS[] = {  // Windows uses only the first few names in the alphabet, hence the leading space
    {{0x6f1f0c51, 0x3a0e, 0x4c55, {0x9b, 0x7e, 0x2d, 0x41, 0x8a, 0x5c, 0x10, 0x01}}, L"{6F1F0C51-3A0E-4C55-9B7E-2D418A5C1001}", L" VaultMesh1", L"VaultMesh conflict", 'c', 0, 10},
    {{0x6f1f0c51, 0x3a0e, 0x4c55, {0x9b, 0x7e, 0x2d, 0x41, 0x8a, 0x5c, 0x10, 0x02}}, L"{6F1F0C51-3A0E-4C55-9B7E-2D418A5C1002}", L" VaultMesh2", L"VaultMesh being sent", 's', 1, 11},
    {{0x6f1f0c51, 0x3a0e, 0x4c55, {0x9b, 0x7e, 0x2d, 0x41, 0x8a, 0x5c, 0x10, 0x03}}, L"{6F1F0C51-3A0E-4C55-9B7E-2D418A5C1003}", L" VaultMesh3", L"VaultMesh kept here", 'k', 2, 12},
};

static HMODULE self;
static LONG alive;
static SRWLOCK lock = SRWLOCK_INIT;

// ---------------------------------------------------------------- asking the app

static struct { wchar_t path[MAX_PATH]; ULONGLONG at; char sign; } recent[256];
static unsigned next_;
static ULONGLONG quiet, looked;
static DWORD letters;

static bool ours(const wchar_t *path) {
    wchar_t c = path[0] & ~0x20;
    if (c < 'A' || c > 'Z' || path[1] != ':' || path[2] != '\\' || !path[3]) return false;
    AcquireSRWLockExclusive(&lock);
    ULONGLONG now = GetTickCount64();
    if (!looked || now - looked > FRESH) {
        DWORD size = sizeof letters, got = 0;
        letters = RegGetValueW(HKEY_CURRENT_USER, KEY, L"Letters", RRF_RT_REG_DWORD, nullptr, &got, &size) == ERROR_SUCCESS ? got : 0;
        looked = now;
    }
    bool yes = letters >> (c - 'A') & 1;
    ReleaseSRWLockExclusive(&lock);
    return yes;
}

/** The app's answer in one letter, or 0 when there was none in time. */
static char ask(const wchar_t *path) {
    wchar_t name[64] = {};
    DWORD session = 0;
    if (!ProcessIdToSessionId(GetCurrentProcessId(), &session)) return 0;
    wsprintfW(name, L"%s%u", PIPE, session);
    // The other end may learn who asks, but may not act in their name.
    HANDLE p = CreateFileW(name, GENERIC_READ | GENERIC_WRITE, 0, nullptr, OPEN_EXISTING, FILE_FLAG_OVERLAPPED | SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION, nullptr);
    if (p == INVALID_HANDLE_VALUE) return 0;
    char answer = 0;
    OVERLAPPED o = {};
    o.hEvent = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    if (o.hEvent) {
        ULONGLONG end = GetTickCount64() + WAIT;
        DWORD n = 0;
        auto done = [&](BOOL ok) {
            if (!ok && GetLastError() != ERROR_IO_PENDING) return false;
            ULONGLONG now = GetTickCount64();
            if (WaitForSingleObject(o.hEvent, now < end ? DWORD(end - now) : 0) == WAIT_OBJECT_0) return GetOverlappedResult(p, &o, &n, FALSE) != 0;
            CancelIoEx(p, &o);
            GetOverlappedResult(p, &o, &n, TRUE);  // the buffer must not be written to after this returns
            return false;
        };
        if (done(WriteFile(p, path, DWORD(lstrlenW(path) * sizeof(wchar_t)), nullptr, &o))) {
            ResetEvent(o.hEvent);
            char got = 0;
            if (done(ReadFile(p, &got, 1, nullptr, &o)) && n == 1) answer = got;
        }
        CloseHandle(o.hEvent);
    }
    CloseHandle(p);
    return answer;
}

static char sign_of(const wchar_t *path) {
    if (!path || lstrlenW(path) >= MAX_PATH || !ours(path)) return '-';
    ULONGLONG now = GetTickCount64();
    char known = 0;
    AcquireSRWLockShared(&lock);
    for (auto &r : recent)
        if (r.at && now - r.at < FRESH && !lstrcmpW(r.path, path)) { known = r.sign; break; }
    bool rest = now < quiet;
    ReleaseSRWLockShared(&lock);
    if (known) return known;  // three kinds ask about the same file, one after the other
    if (rest) return '-';
    char got = ask(path);
    AcquireSRWLockExclusive(&lock);
    now = GetTickCount64();
    if (!got) quiet = now + REST;
    else {
        auto &r = recent[next_++ % ARRAYSIZE(recent)];
        lstrcpynW(r.path, path, MAX_PATH);
        r.at = now;
        r.sign = got;
    }
    ReleaseSRWLockExclusive(&lock);
    return got ? got : '-';
}

// ---------------------------------------------------------------- what Explorer talks to

struct Overlay final : IShellIconOverlayIdentifier {
    LONG refs = 1;
    const Kind &kind;
    explicit Overlay(const Kind &k) : kind(k) { InterlockedIncrement(&alive); }
    ~Overlay() { InterlockedDecrement(&alive); }
    STDMETHODIMP QueryInterface(REFIID id, void **out) override {
        if (!out) return E_POINTER;
        *out = id == IID_IUnknown || id == IID_IShellIconOverlayIdentifier ? static_cast<IShellIconOverlayIdentifier *>(this) : nullptr;
        if (!*out) return E_NOINTERFACE;
        AddRef();
        return S_OK;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&refs); }
    STDMETHODIMP_(ULONG) Release() override {
        LONG n = InterlockedDecrement(&refs);
        if (!n) delete this;
        return n;
    }
    STDMETHODIMP IsMemberOf(PCWSTR path, DWORD) override { return sign_of(path) == kind.sign ? S_OK : S_FALSE; }
    STDMETHODIMP GetOverlayInfo(PWSTR file, int max, int *index, DWORD *flags) override {
        if (!file || !index || !flags || max <= 0) return E_POINTER;
        DWORD n = GetModuleFileNameW(self, file, DWORD(max));
        if (!n || n >= DWORD(max)) return E_FAIL;
        *index = kind.icon;
        *flags = ISIOI_ICONFILE | ISIOI_ICONINDEX;
        return S_OK;
    }
    STDMETHODIMP GetPriority(int *p) override {
        if (!p) return E_POINTER;
        *p = kind.priority;
        return S_OK;
    }
};

struct Factory final : IClassFactory {
    LONG refs = 1;
    const Kind &kind;
    explicit Factory(const Kind &k) : kind(k) { InterlockedIncrement(&alive); }
    ~Factory() { InterlockedDecrement(&alive); }
    STDMETHODIMP QueryInterface(REFIID id, void **out) override {
        if (!out) return E_POINTER;
        *out = id == IID_IUnknown || id == IID_IClassFactory ? static_cast<IClassFactory *>(this) : nullptr;
        if (!*out) return E_NOINTERFACE;
        AddRef();
        return S_OK;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&refs); }
    STDMETHODIMP_(ULONG) Release() override {
        LONG n = InterlockedDecrement(&refs);
        if (!n) delete this;
        return n;
    }
    STDMETHODIMP CreateInstance(IUnknown *outer, REFIID id, void **out) override {
        if (!out) return E_POINTER;
        *out = nullptr;
        if (outer) return CLASS_E_NOAGGREGATION;
        auto *o = new (std::nothrow) Overlay(kind);
        if (!o) return E_OUTOFMEMORY;
        HRESULT hr = o->QueryInterface(id, out);
        o->Release();
        return hr;
    }
    STDMETHODIMP LockServer(BOOL on) override {
        on ? InterlockedIncrement(&alive) : InterlockedDecrement(&alive);
        return S_OK;
    }
};

STDAPI DllGetClassObject(REFCLSID id, REFIID iid, void **out) {
    if (!out) return E_POINTER;
    *out = nullptr;
    for (auto &k : KINDS)
        if (id == k.id) {
            auto *f = new (std::nothrow) Factory(k);
            if (!f) return E_OUTOFMEMORY;
            HRESULT hr = f->QueryInterface(iid, out);
            f->Release();
            return hr;
        }
    return CLASS_E_CLASSNOTAVAILABLE;
}

STDAPI DllCanUnloadNow() { return alive ? S_FALSE : S_OK; }

// ---------------------------------------------------------------- setting up, by an administrator: regsvr32 VaultMeshIcons.dll
//
// Explorer of every user loads the file, so it is copied to where only administrators can change it.

static bool home(wchar_t *folder, wchar_t *file) {
    PWSTR p = nullptr;
    bool ok = SUCCEEDED(SHGetKnownFolderPath(FOLDERID_ProgramFiles, 0, nullptr, &p)) && lstrlenW(p) < 200;
    if (ok) {
        wsprintfW(folder, L"%s\\VaultMesh Icons", p);
        wsprintfW(file, L"%s\\VaultMeshIcons.dll", folder);
    }
    CoTaskMemFree(p);
    return ok;
}

static LSTATUS put(const wchar_t *key, const wchar_t *name, const wchar_t *text) {
    return RegSetKeyValueW(HKEY_LOCAL_MACHINE, key, name, REG_SZ, text, DWORD((lstrlenW(text) + 1) * sizeof(wchar_t)));
}

STDAPI DllUnregisterServer() {
    LSTATUS bad = 0;
    auto note = [&](LSTATUS s) { if (s && s != ERROR_FILE_NOT_FOUND && s != ERROR_PATH_NOT_FOUND && !bad) bad = s; };
    for (auto &k : KINDS) {
        wchar_t key[300];
        wsprintfW(key, L"%s%s", SLOTS, k.slot);
        note(RegDeleteTreeW(HKEY_LOCAL_MACHINE, key));
        wsprintfW(key, L"SOFTWARE\\Classes\\CLSID\\%s", k.text);
        note(RegDeleteTreeW(HKEY_LOCAL_MACHINE, key));
        note(RegDeleteKeyValueW(HKEY_LOCAL_MACHINE, APPROVED, k.text));
    }
    wchar_t folder[MAX_PATH], file[MAX_PATH];
    if (home(folder, file) && !DeleteFileW(file) && GetLastError() == ERROR_ACCESS_DENIED) {  // Explorer still has it open: gone after a restart
        MoveFileExW(file, nullptr, MOVEFILE_DELAY_UNTIL_REBOOT);
        MoveFileExW(folder, nullptr, MOVEFILE_DELAY_UNTIL_REBOOT);
    } else RemoveDirectoryW(folder);
    SHChangeNotify(SHCNE_ASSOCCHANGED, SHCNF_IDLIST, nullptr, nullptr);
    return HRESULT_FROM_WIN32(bad);
}

STDAPI DllRegisterServer() {
    wchar_t folder[MAX_PATH], file[MAX_PATH], from[MAX_PATH], aside[MAX_PATH];
    DWORD n = GetModuleFileNameW(self, from, MAX_PATH);
    if (!n || n >= MAX_PATH || !home(folder, file)) return E_FAIL;
    if (!CreateDirectoryW(folder, nullptr) && GetLastError() != ERROR_ALREADY_EXISTS) return HRESULT_FROM_WIN32(GetLastError());
    if (lstrcmpiW(from, file) && !CopyFileW(from, file, FALSE)) {  // an earlier one is in use: it can be moved, not replaced
        wsprintfW(aside, L"%s.%u.old", file, GetTickCount());
        if (!MoveFileExW(file, aside, 0) || !CopyFileW(from, file, FALSE)) return HRESULT_FROM_WIN32(GetLastError());
        MoveFileExW(aside, nullptr, MOVEFILE_DELAY_UNTIL_REBOOT);
    }
    LSTATUS s = 0;
    for (auto &k : KINDS) {
        wchar_t key[300], server[300];
        wsprintfW(key, L"SOFTWARE\\Classes\\CLSID\\%s", k.text);
        wsprintfW(server, L"%s\\InprocServer32", key);
        if (!s) s = put(key, nullptr, k.title);
        if (!s) s = put(server, nullptr, file);
        if (!s) s = put(server, L"ThreadingModel", L"Apartment");
        if (!s) s = put(APPROVED, k.text, k.title);
        wsprintfW(key, L"%s%s", SLOTS, k.slot);
        if (!s) s = put(key, nullptr, k.text);
    }
    if (s) {
        DllUnregisterServer();
        return HRESULT_FROM_WIN32(s);
    }
    SHChangeNotify(SHCNE_ASSOCCHANGED, SHCNF_IDLIST, nullptr, nullptr);
    return S_OK;
}

BOOL WINAPI DllMain(HINSTANCE h, DWORD why, void *) {
    if (why == DLL_PROCESS_ATTACH) {
        self = h;
        DisableThreadLibraryCalls(h);
    }
    return TRUE;
}

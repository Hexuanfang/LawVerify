#include <windows.h>
#include <shobjidl.h>
#include <wrl/client.h>

using Microsoft::WRL::ComPtr;
using PathReceiver = void (__cdecl *)(const wchar_t*, size_t, void*);

namespace {
constexpr DWORD SelectDirectory = 100;

class DialogEvents final : public IFileDialogEvents, public IFileDialogControlEvents {
public:
    PWSTR directory = nullptr;
    HRESULT directoryError = S_OK;

    ~DialogEvents() { CoTaskMemFree(directory); }

    IFACEMETHODIMP QueryInterface(REFIID iid, void** object) override {
        *object = nullptr;
        if (iid == __uuidof(IUnknown) || iid == __uuidof(IFileDialogEvents)) {
            *object = static_cast<IFileDialogEvents*>(this);
        } else if (iid == __uuidof(IFileDialogControlEvents)) {
            *object = static_cast<IFileDialogControlEvents*>(this);
        }
        if (!*object) return E_NOINTERFACE;
        AddRef();
        return S_OK;
    }

    IFACEMETHODIMP_(ULONG) AddRef() override { return ++refs_; }
    IFACEMETHODIMP_(ULONG) Release() override { return --refs_; }

    IFACEMETHODIMP OnButtonClicked(IFileDialogCustomize* controls, DWORD id) override {
        if (id != SelectDirectory) return S_OK;
        ComPtr<IFileDialog> dialog;
        auto hr = controls->QueryInterface(IID_PPV_ARGS(&dialog));
        if (FAILED(hr)) return hr;
        ComPtr<IShellItem> folder;
        SFGAOF flags = 0;
        constexpr SFGAOF required = SFGAO_FOLDER | SFGAO_FILESYSTEM;
        if (FAILED(dialog->GetCurrentSelection(&folder)) ||
            FAILED(folder->GetAttributes(required, &flags)) || (flags & required) != required) {
            folder.Reset();
            hr = dialog->GetFolder(&folder);
        }
        if (SUCCEEDED(hr)) hr = folder->GetDisplayName(SIGDN_FILESYSPATH, &directory);
        directoryError = hr;
        return dialog->Close(hr);
    }

    IFACEMETHODIMP OnFileOk(IFileDialog*) override { return S_OK; }
    IFACEMETHODIMP OnFolderChanging(IFileDialog*, IShellItem*) override { return S_OK; }
    IFACEMETHODIMP OnFolderChange(IFileDialog*) override { return S_OK; }
    IFACEMETHODIMP OnSelectionChange(IFileDialog*) override { return S_OK; }
    IFACEMETHODIMP OnTypeChange(IFileDialog*) override { return S_OK; }
    IFACEMETHODIMP OnShareViolation(IFileDialog*, IShellItem*, FDE_SHAREVIOLATION_RESPONSE* response) override { *response = FDESVR_DEFAULT; return S_OK; }
    IFACEMETHODIMP OnOverwrite(IFileDialog*, IShellItem*, FDE_OVERWRITE_RESPONSE* response) override { *response = FDEOR_DEFAULT; return S_OK; }
    IFACEMETHODIMP OnItemSelected(IFileDialogCustomize*, DWORD, DWORD) override { return S_OK; }
    IFACEMETHODIMP OnCheckButtonToggled(IFileDialogCustomize*, DWORD, BOOL) override { return S_OK; }
    IFACEMETHODIMP OnControlActivating(IFileDialogCustomize*, DWORD) override { return S_OK; }

private:
    // 事件对象由下面的模态调用持有，退出前取消订阅。回调都在同一 STA 线程。
    ULONG refs_ = 1;
};

HRESULT openDialog(HWND owner, BOOL documentsOnly, PathReceiver receive, void* context) {
    DialogEvents events;
    ComPtr<IFileOpenDialog> dialog;
    auto hr = CoCreateInstance(__uuidof(FileOpenDialog), nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&dialog));
    if (FAILED(hr)) return hr;

    FILEOPENDIALOGOPTIONS options;
    hr = dialog->GetOptions(&options);
    if (FAILED(hr)) return hr;
    hr = dialog->SetOptions(options | FOS_ALLOWMULTISELECT | FOS_FORCEFILESYSTEM | FOS_FILEMUSTEXIST | FOS_NOCHANGEDIR | FOS_DONTADDTORECENT);
    if (FAILED(hr)) return hr;
    hr = dialog->SetTitle(L"选择文件或文件夹");
    if (FAILED(hr)) return hr;
    hr = dialog->SetOkButtonLabel(L"选择");
    if (FAILED(hr)) return hr;
    if (documentsOnly) {
        const COMDLG_FILTERSPEC filters[] = {
            {L"待核验文书", L"*.docx;*.txt;*.md"},
            {L"所有文件", L"*.*"},
        };
        hr = dialog->SetFileTypes(ARRAYSIZE(filters), filters);
        if (FAILED(hr)) return hr;
    }

    ComPtr<IFileDialogCustomize> controls;
    hr = dialog.As(&controls);
    if (FAILED(hr)) return hr;
    hr = controls->AddPushButton(SelectDirectory, L"选择此文件夹");
    if (FAILED(hr)) return hr;

    DWORD cookie = 0;
    hr = dialog->Advise(&events, &cookie);
    if (FAILED(hr)) return hr;
    hr = dialog->Show(owner);
    dialog->Unadvise(cookie);
    if (FAILED(events.directoryError)) return events.directoryError;
    if (FAILED(hr)) return hr;

    if (events.directory) {
        receive(events.directory, lstrlenW(events.directory), context);
        return S_OK;
    }

    ComPtr<IShellItemArray> items;
    hr = dialog->GetResults(&items);
    if (FAILED(hr)) return hr;
    DWORD count = 0;
    hr = items->GetCount(&count);
    if (FAILED(hr)) return hr;
    for (DWORD index = 0; index < count; ++index) {
        ComPtr<IShellItem> item;
        hr = items->GetItemAt(index, &item);
        if (FAILED(hr)) return hr;
        PWSTR path = nullptr;
        hr = item->GetDisplayName(SIGDN_FILESYSPATH, &path);
        if (FAILED(hr)) return hr;
        receive(path, lstrlenW(path), context);
        CoTaskMemFree(path);
    }
    return S_OK;
}
}

extern "C" HRESULT lawverify_pick_paths(HWND owner, BOOL documentsOnly, PathReceiver receive, void* context) {
    const auto hr = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE);
    if (FAILED(hr)) return hr;
    const auto result = openDialog(owner, documentsOnly, receive, context);
    CoUninitialize();
    return result;
}

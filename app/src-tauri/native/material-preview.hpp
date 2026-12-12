// Windows PDF 页面读取。应用内展示由 SuperDoc 统一负责。
#include <algorithm>
#include <cmath>
#include <vector>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Data.Pdf.h>
#include <winrt/Windows.Graphics.Imaging.h>
#include <winrt/Windows.Storage.Streams.h>

using PreviewReceiver = void (__cdecl *)(uint32_t, const uint8_t*, uint32_t, void*);

extern "C" HRESULT lawverify_read_pdf_page(
    const uint8_t* bytes, uint32_t length, uint32_t index, PreviewReceiver receive, void* context) {
    if (length == 0) return E_INVALIDARG;
    using namespace winrt::Windows::Storage::Streams;
    using namespace winrt::Windows::Data::Pdf;
    using winrt::Windows::Graphics::Imaging::BitmapEncoder;
    try {
        winrt::init_apartment(winrt::apartment_type::multi_threaded);
        struct Apartment {
            ~Apartment() { winrt::uninit_apartment(); }
        } apartment;

        InMemoryRandomAccessStream input;
        DataWriter writer(input);
        writer.WriteBytes({bytes, bytes + length});
        writer.StoreAsync().get();
        writer.DetachStream();
        input.Seek(0);

        auto document = PdfDocument::LoadFromStreamAsync(input).get();
        const auto pages = document.PageCount();
        if (index >= pages) return E_INVALIDARG;
        auto page = document.GetPage(index);
        const auto size = page.Size();
        if (!std::isfinite(size.Width) || !std::isfinite(size.Height) || size.Width <= 0 || size.Height <= 0) {
            return E_INVALIDARG;
        }
        const float scale = (std::min)(1.8f, 1650.0f / (std::max)(size.Width, size.Height));
        PdfPageRenderOptions options;
        options.DestinationWidth((std::max)(1u, static_cast<uint32_t>(size.Width * scale)));
        options.DestinationHeight((std::max)(1u, static_cast<uint32_t>(size.Height * scale)));
        options.BitmapEncoderId(BitmapEncoder::PngEncoderId());

        InMemoryRandomAccessStream output;
        page.RenderToStreamAsync(output, options).get();
        page.Close();
        DataReader reader(output.GetInputStreamAt(0));
        const auto sizeInBytes = reader.LoadAsync(static_cast<uint32_t>(output.Size())).get();
        std::vector<uint8_t> image(sizeInBytes);
        reader.ReadBytes(image);
        receive(pages, image.data(), sizeInBytes, context);
        return S_OK;
    } catch (const winrt::hresult_error& error) {
        return error.code();
    } catch (...) {
        return E_FAIL;
    }
}

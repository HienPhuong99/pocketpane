# PocketPane

**Đưa iPhone lên màn hình Windows. Xem, bấm, gõ, chép ảnh, gửi tệp, khỏi cần cầm máy lên.**

👉 **[Hướng dẫn sử dụng](HUONG-DAN.md)**: đọc 3 phút là dùng được.

## Có gì hay?

- 📱 **Chiếu màn hình có tiếng** qua Wi-Fi, không cần cáp, không cần cài gì lên iPhone.
- 🖱️ **Điều khiển bằng chuột và bàn phím**, gõ được tiếng Việt. Từ iOS 27, kéo tới đâu iPhone chạy theo tới đó.
- ✨ **Nhờ AI làm hộ**: gõ một câu, Claude hoặc Gemini tự bấm trên iPhone.
- 📸 **Chụp, quay màn hình** bằng một phím.
- 🖼️ **Chép ảnh, video gốc sang PC** qua cáp, tự bỏ qua ảnh đã chép.
- 📁 **Gửi tệp qua lại**: kéo thả vào cửa sổ là xong.
- 📋 **Chép dán chung** giữa iPhone và PC, lấy được cả chữ ở chỗ không cho bôi đen.
- 🔔 **Xem thông báo iPhone** ngay trên PC.
- 🌐 **Điều khiển từ xa** iPhone hoặc PC từ máy khác, chỉ cần quét mã QR.

## iPhone của tôi dùng được gì?

| | iOS 27 trở lên | iOS 26 trở xuống |
|---|---|---|
| Chiếu màn hình, chụp, quay | ✅ | ✅ |
| Chép ảnh qua cáp, gửi tệp | ✅ | ✅ |
| Điều khiển bằng chuột, bàn phím | ✅ Cắm cáp một lần, sau đó dùng Wi-Fi | ⚠️ Cần cáp và một ứng dụng phụ |
| Nhờ AI | ✅ | ⚠️ Khi đã bật được điều khiển |
| Thông báo, chép chữ sang PC, mở app nhanh, điều khiển iPhone từ xa | ✅ | ❌ |

## Cài đặt

Cần Windows 10 hoặc 11. PC và iPhone dùng chung Wi-Fi.

1. Vào trang **[Releases](https://github.com/HienPhuong99/pocketpane/releases/latest)**, tải **PocketPane.zip**.
2. Giải nén vào một thư mục cố định, ví dụ `C:\Apps`.
3. Mở **`PocketPane.exe`** và nhập mã bản quyền. Windows báo ứng dụng lạ thì bấm **More info > Run anyway** (app chưa mua chữ ký số).

Có bản mới, app sẽ báo và tự cập nhật khi bạn bấm.

<details>
<summary>Cài từ mã nguồn</summary>

1. Bấm **Code > Download ZIP**, giải nén vào một thư mục cố định, ví dụ `C:\Apps\pocketpane`.
2. Bấm đúp **`install.bat`**, chờ vài phút. Máy chưa có Python 3.12 thì nó tự tải bản riêng.
3. Mở **PocketPane** ngoài Desktop.

Lỡ dời thư mục đi chỗ khác? Chạy lại `install.bat`. Cài kiểu này thì app vẫn báo bản mới, nhưng bạn phải tự tải.

</details>

## Riêng tư

- Hình và thao tác đi thẳng giữa iPhone và PC của bạn.
- Chỉ ra ngoài khi bạn tự bật: **Nhờ AI** (gửi nội dung màn hình cho Anthropic hoặc Google) và **điều khiển qua Internet** (đi qua Cloudflare, có mã hóa).
- Vài giờ một lần, app hỏi GitHub xem có bản mới không, không gửi gì về bạn hay iPhone. Tắt được trong **Cài đặt**.

## Tài liệu khác

- [Tài liệu kỹ thuật](docs/KY-THUAT.md): điều khiển qua USB cho iOS cũ, tệp cấu hình, cách app hoạt động, tự dựng app.
- [Lộ trình](docs/PLAN.md) · [Báo cáo thay đổi](docs/REPORT.md)

## Nguồn gốc và giấy phép

PocketPane là bản fork của [0xCodez/iphone-mirror-windows](https://github.com/0xCodez/iphone-mirror-windows), phát hành theo [GPL-3.0](LICENSE). Mô-đun `iphone_mirror/fairplay/` chuyển thể từ *playfair*, cũng GPL-3.0 (xem [licenses/playfair-LICENSE.md](licenses/playfair-LICENSE.md)).

## Ghi nhận đóng góp

- [UxPlay](https://github.com/FDH2/UxPlay), [RPiPlay](https://github.com/FD-/RPiPlay) và [shairplay](https://github.com/juhovh/shairplay), cùng các tác giả của bộ mã FairPlay *playfair* đi kèm trong các dự án đó. Việc xử lý giao thức tại đây được đối chiếu kỹ với UxPlay.
- [pymobiledevice3](https://github.com/doronz88/pymobiledevice3) hỗ trợ giao tiếp với iPhone qua kết nối USB.
- [Appium WebDriverAgent](https://github.com/appium/WebDriverAgent) hỗ trợ gửi thao tác điều khiển trên iPhone.
- [PyAV](https://github.com/PyAV-Org/PyAV) và FFmpeg phục vụ giải mã và xử lý đa phương tiện.
- [PySide6](https://doc.qt.io/qtforpython-6/) (Qt for Python) xây dựng giao diện cửa sổ.
- [python-zeroconf](https://github.com/python-zeroconf/python-zeroconf) xử lý quảng bá mDNS.
- Các vector kiểm thử FairPlay được lấy từ [openairplay/airplay2-receiver](https://github.com/openairplay/airplay2-receiver) và [omarroth/doubletake](https://github.com/omarroth/doubletake).

## Miễn trừ trách nhiệm

Dự án này không liên kết, không được chứng nhận hay tài trợ bởi Apple Inc. AirPlay, iPhone, FairPlay và iOS là các nhãn hiệu thương mại của Apple Inc., đã đăng ký tại Hoa Kỳ và các quốc gia khác. Chỉ sử dụng phần mềm với thiết bị và nội dung mà bạn có quyền phản chiếu hợp pháp.

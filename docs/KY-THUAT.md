# PocketPane: tài liệu kỹ thuật

Dành cho người muốn hiểu sâu, dùng iPhone đời cũ hoặc tự dựng app. Chỉ cần dùng thì đọc [Hướng dẫn sử dụng](../HUONG-DAN.md).

## `install.bat` làm gì

`install.bat` sẽ tự động thực hiện:

- Tìm Python 3.12+ có sẵn (`python`, sau đó `py -3`; alias "python" giả của Microsoft Store sẽ tự động bị bỏ qua). Nếu máy chưa có, script sẽ tải gói Python 3.12 chính thức từ `nuget.org` (khoảng 15 MB), kiểm tra mã băm SHA-256 và giải nén vào `%LOCALAPPDATA%\PocketPane\python` mà không can thiệp vào hệ thống hay biến môi trường `PATH`.
- Tạo môi trường ảo (virtual environment) riêng tại `%LOCALAPPDATA%\PocketPane\venv`.
- Cài đặt các thư viện cần thiết từ `requirements.txt` vào môi trường ảo đó.
- Tạo shortcut **PocketPane** ngoài Desktop và trong Start Menu. Shortcut này chạy `pythonw -m iphone_mirror` từ thư mục mã nguồn nên sẽ không mở kèm cửa sổ dòng lệnh (console).

Toàn bộ quá trình cài đặt đều hỗ trợ đường dẫn có dấu tiếng Việt (ví dụ tên người dùng Windows có dấu): shortcut được tạo qua giao diện Unicode `IShellLinkW` (`tools\shortcuts.ps1`) và việc tải Python được xử lý bởi `tools\get_python.ps1`.

Nếu sau này bạn di chuyển thư mục sang nơi khác, chỉ cần chạy lại `install.bat` để cập nhật lại đường dẫn shortcut. Ngoài ra, bạn có thể chạy `run.bat` để mở ứng dụng trực tiếp không qua shortcut, và dùng `control.bat` cho công cụ hỗ trợ điều khiển USB (xem bên dưới).

## iOS 27 trở lên: nối trực tiếp

Với iOS 27 trở lên, PocketPane lấy hình, tiếng và gửi chạm thẳng tới iPhone. Không cần WebDriverAgent, không cần bật Phản chiếu màn hình.

1. **Lần đầu:** cắm cáp USB, bấm **Tin cậy** và bật **Chế độ nhà phát triển** trên iPhone (đã cài Apple Devices trên PC), rồi nhấn `Ctrl + U`. PocketPane tự ghi nhớ iPhone này.
2. **Từ lần sau:** không cần cáp. Mở PocketPane khi iPhone đang thức và cùng Wi-Fi, cửa sổ tự nối. Rút cáp hay rời Wi-Fi rồi quay lại thì cửa sổ cũng tự nối lại. Đang dùng Wi-Fi mà cắm cáp thì cửa sổ tự chuyển sang cáp, hình ngắt vài giây; nó chờ nếu bạn đang chạm, đang quay màn hình, AI đang làm hoặc có thiết bị khác đang điều khiển. Không nối được qua Wi-Fi thì cắm cáp lại một lần: iPhone có thể đã quên máy này, PocketPane sẽ tự ghép lại. Tắt bằng menu **Tự kết nối với iPhone của tôi**.

- **Chuột là ngón tay:** iPhone nhận chạm ngay khi bạn nhấn và đi theo chuột khi kéo. Kéo từ mép dưới lên để về màn hình chính, kéo lên rồi giữ để chuyển ứng dụng. Con lăn cuộn mượt. `Ctrl` + kéo là hai ngón (phóng to, thu nhỏ, xoay).
- **PC có màn hình cảm ứng:** chạm thẳng vào hình iPhone trong cửa sổ, tối đa 5 ngón cùng lúc: chụm để phóng to, thu nhỏ, chơi game nhiều ngón.
- **Thông báo iPhone trên PC:** khi đang kết nối, thông báo hiện băng trên iPhone cũng hiện ở góc màn hình PC, kể cả khi cửa sổ đang thu nhỏ; bấm vào để mở cửa sổ. Bật tắt bằng menu **Hiện thông báo iPhone trên PC này**. PC chỉ có những thông báo mà iPhone hiện ra màn hình; khi iPhone khóa và đang ẩn nội dung thì chỉ có tên ứng dụng và số thông báo. Chưa trả lời được từ thông báo.

**Máy ảnh và micro của iPhone:** khi PocketPane đang điều khiển, iOS không cho ứng dụng nào trên iPhone dùng máy ảnh (Camera, Zalo... chỉ hiện màn hình đen). Đây là quy định của iOS. Cần quét mã hay chụp ảnh thì tắt điều khiển (**Ctrl+U**). Ngược lại, khi máy ảnh hoặc micro đang được dùng thì PocketPane không nối vào được.

**Đừng đặt iPhone lên máy tính xách tay:** nam châm MagSafe có thể làm máy tưởng nắp đã đóng rồi đi ngủ, và mọi kết nối bị ngắt. PocketPane tự nối lại khi máy thức dậy.

Truyền hình liên tục làm iPhone nóng hơn và tốn pin hơn bình thường.

## Điều khiển qua USB (iOS 26 trở xuống)

Giao thức AirPlay chỉ truyền hình ảnh và âm thanh. Để gửi thao tác chạm và phím bấm ngược về điện thoại, PocketPane giao tiếp với [WebDriverAgent](https://github.com/appium/WebDriverAgent) (WDA) — máy chủ tự động hóa mã nguồn mở của Appium xây dựng trên XCUITest của Apple, chạy như một ứng dụng nhỏ trên iPhone. PocketPane khởi chạy WDA qua cáp USB bằng [pymobiledevice3](https://github.com/doronz88/pymobiledevice3). Bạn không cần máy Mac, và với iOS 17.4 trở lên (cũng như iOS 16 trở xuống) cũng không cần quyền Quản trị viên (Administrator). Riêng iOS 17.0 – 17.3 bắt buộc phải có quyền Administrator: hãy cập nhật iOS, hoặc chạy `pymobiledevice3 remote tunneld` dưới quyền Administrator trước khi bật điều khiển.

Cần có: cáp USB, một Apple ID (tài khoản miễn phí là đủ), và **Apple Devices** từ Microsoft Store hoặc **iTunes tải từ [apple.com](https://www.apple.com/itunes/)**. Sideloadly cần bản iTunes từ `apple.com`, không dùng được bản Microsoft Store.

**Cách thiết lập nhanh nhất:** nhấp chuột phải vào cửa sổ > **Cài đặt điều khiển iPhone...** (hoặc bấm nút **Hướng dẫn cài đặt** khi bật điều khiển báo lỗi). Cửa sổ này hiển thị danh sách từng bước dưới đây kèm đèn trạng thái xanh, cam hoặc đỏ và thông tin chi tiết, tự động kiểm tra lại sau mỗi vài giây trong lúc bạn thao tác trên điện thoại, đồng thời cung cấp sẵn các nút bấm hỗ trợ: *Get Apple Devices*, *Get iTunes* (cho Windows bản cũ), *Show Developer Mode*, *Download WebDriverAgent* (mở sẵn file `.ipa` trong Explorer), *Open Sideloadly* và cuối cùng là *Turn on control*. Công cụ cũng tự đọc ngày hết hạn chữ ký của WebDriverAgent (Apple ID miễn phí có hạn 7 ngày); nếu bật điều khiển khi còn dưới 2 ngày là hết hạn, ứng dụng sẽ hiện thông báo nhắc bạn cài lại.

Nếu muốn thao tác thủ công bằng dòng lệnh, hãy mở Terminal (Command Prompt hoặc PowerShell) tại thư mục mã nguồn. File `control.bat` chạy trực tiếp bằng môi trường Python riêng của ứng dụng nên không cần kích hoạt thủ công (tương đương lệnh `python -m iphone_mirror.control ...` bên trong môi trường đó):

1. **Kết nối iPhone.** Cài đặt **iTunes từ apple.com** (hoặc Apple Devices), cắm cáp kết nối iPhone với PC, mở khóa điện thoại và nhấn **Trust** (Tin cậy) khi được hỏi.
2. **Bật Chế độ nhà phát triển (Developer Mode).** Chạy lệnh:

   ```bat
   control.bat reveal-dev-mode
   ```

   Lệnh này làm hiện tùy chọn Developer Mode trong phần Cài đặt của iPhone (tùy chọn này cũng tự xuất hiện sau khi cài WebDriverAgent ở bước 4). Trên iPhone, vào *Settings > Privacy & Security > **Developer Mode*** (Cài đặt > Quyền riêng tư & Bảo mật > Chế độ nhà phát triển), gạt bật và xác nhận. Điện thoại sẽ khởi động lại; sau khi mở khóa, hãy xác nhận **Turn On** thêm một lần nữa.
3. **Tải WebDriverAgent.** Chạy lệnh:

   ```bat
   control.bat get-wda
   ```

   Lệnh sẽ tải bản WebDriverAgent dựng sẵn của Appium (một phiên bản cố định, có đối chiếu mã SHA-256) và lưu thành `WebDriverAgentRunner.ipa` trong thư mục `Downloads` của bạn.
4. **Cài đặt lên iPhone.** Mở [Sideloadly](https://sideloadly.io), chọn iPhone của bạn và file `WebDriverAgentRunner.ipa`, nhập Apple ID rồi nhấn Start. Sideloadly sẽ ký ứng dụng bằng Apple ID của bạn và cài vào máy. Với Apple ID **miễn phí**, chữ ký có hiệu lực trong **7 ngày**: hết hạn này bạn chỉ cần cài đè lại qua Sideloadly (tài khoản Apple Developer trả phí có hạn 1 năm).
5. **Tin cậy hồ sơ nhà phát triển.** Trên iPhone, vào *Settings > General > **VPN & Device Management*** (Cài đặt > Cài đặt chung > Quản lý VPN & thiết bị), chạm vào Apple ID của bạn dưới mục "Developer App" rồi chọn **Trust** (Tin cậy).
6. **Kiểm tra tổng thể.** Chạy lệnh:

   ```bat
   control.bat doctor
   ```

   và xử lý các mục còn báo lỗi cho đến khi tất cả đều đạt.
7. **Bật điều khiển.** Trong cửa sổ PocketPane, nhấn **Ctrl + U**, bấm vào biểu tượng bàn tay trên thanh công cụ, hoặc nhấp chuột phải > **Điều khiển iPhone**. Nút bấm sẽ nhấp nháy màu cam trong lúc khởi động WDA (lần đầu tiên sẽ tải và gắn thêm Developer Disk Image nên có thể mất khoảng một phút) và chuyển sang màu xanh lá khi sẵn sàng.

WebDriverAgent lắng nghe trên cổng `8100` của iPhone, có thể truy cập được qua cả Wi-Fi lẫn đường truyền chuyển tiếp USB (USB forward). Khi bạn bật điều khiển, ứng dụng sẽ ưu tiên tìm phiên WDA đang chạy sẵn (qua cả USB forward lẫn địa chỉ Wi-Fi của iPhone), và chỉ khởi chạy phiên mới qua USB nếu chưa có. Nhờ vậy, khi WDA đã chạy, dữ liệu điều khiển có thể đi qua Wi-Fi. Tuy nhiên bạn vẫn nên giữ cáp cắm trong quá trình sử dụng, vì vòng đời của WDA gắn liền với phiên XCUITest đã khởi chạy nó — rút cáp thường sẽ làm kết thúc phiên này.

### Các lệnh hỗ trợ

Cú pháp: `control.bat LỆNH` (hoặc `python -m iphone_mirror.control LỆNH`; thêm `--help` sau bất kỳ lệnh nào để xem chi tiết tùy chọn):

| Lệnh | Chức năng |
|---|---|
| `doctor` | Kiểm tra toàn bộ điều kiện cần thiết cho điều khiển USB, bao gồm thời hạn chữ ký WebDriverAgent (thêm `--ip ĐỊA_CHỈ` để kiểm tra cả kết nối WDA qua Wi-Fi) |
| `reveal-dev-mode` | Làm xuất hiện mục bật Developer Mode trong Cài đặt của iPhone |
| `get-wda` | Tải WebDriverAgent về dưới tên `WebDriverAgentRunner.ipa` (dùng `--out ĐƯỜNG_DẪN` nếu muốn lưu ở nơi khác) |
| `start` | Khởi chạy WebDriverAgent qua USB độc lập (không cần mở giao diện chính) và giữ chạy cho tới khi nhấn `Ctrl+C` |
| `tap X Y` | Chạm vào tọa độ `X, Y` (đơn vị point) trên phiên WDA đang chạy |
| `home` | Trở về màn hình chính (Home Screen) |
| `type TEXT` | Gõ chuỗi `TEXT` vào ô nhập liệu đang chọn (`\n` = Enter, `\b` = Backspace) |

Các lệnh `tap`, `home` và `type` mặc định gửi tới `http://127.0.0.1:8100` trừ khi bạn chỉ định `--url`.

### Điều khiển USB không chạy

- Chạy lệnh `control.bat doctor` (hoặc mở **Cài đặt điều khiển iPhone...**) và khắc phục theo hướng dẫn.
- Chữ ký bằng Apple ID miễn phí sẽ hết hạn sau 7 ngày: nếu WDA đột ngột không thể khởi chạy, hãy cài đặt lại `WebDriverAgentRunner.ipa` bằng Sideloadly.
- Nếu điện thoại báo "Untrusted Developer" (Nhà phát triển chưa được tin cậy): hãy vào *Settings > General > VPN & Device Management* để bấm **Trust**.
- Các file nhật ký nằm tại `%LOCALAPPDATA%\PocketPane\*.log`: gồm `pocketpane.log` cho ứng dụng chính và `wda_runner.log` / `wda_forward.log` cho các tiến trình WebDriverAgent.

## Nhờ AI: chi tiết

- **Dùng gói Claude hoặc gói Google của bạn, không dùng API trả tiền.** Chọn AI trong menu **Chọn AI**. Cần cài một trong hai chương trình trên PC và tự đăng nhập một lần:
  - Claude: [Claude Code](https://claude.com/claude-code), đăng nhập bằng `claude auth login`.
  - Gemini: [Antigravity CLI](https://antigravity.google/docs/cli/) (`winget install Google.AntigravityCLI`), đăng nhập bằng `agy login`.

  PocketPane chỉ khởi động chương trình đó, không thấy tài khoản của bạn và bỏ mọi khóa API khỏi môi trường chạy. Nó tự dừng nếu Claude báo đang tính tiền ngoài gói, và tắt AI Credits của Google trong phiên của mình. Riêng khi bạn đăng nhập Antigravity bằng dự án Google Cloud (Pay As You Go), Google vẫn tính tiền dự án đó.
- **Dùng lại yêu cầu:** phím mũi tên lên/xuống trong ô Nhờ AI gọi lại các yêu cầu trước. Menu **Yêu cầu AI đã lưu** lưu yêu cầu hay dùng để chạy lại bằng một cú bấm.
- **Tiết kiệm:** mặc định dùng Claude Haiku. AI đọc danh sách nút dạng chữ trước, chỉ chụp màn hình khi cần. Cuộc trò chuyện tự quên sau 10 phút, mỗi yêu cầu tối đa 40 bước.
- **Quyền:** AI chỉ có công cụ iPhone, không đọc tệp hay chạy lệnh trên PC. Nội dung màn hình iPhone được gửi cho Anthropic hoặc Google khi AI đang làm; Google có thể dùng nó để cải thiện sản phẩm, tắt bằng `/config` trong `agy` (Enable Telemetry). AI được dặn không gõ mật khẩu.
- **Hỏi trước khi làm:** trước khi AI bấm nút như Gửi, Đăng, Gọi, Mua, Thanh toán, Xóa, Cho phép, bấm vào chỗ không có tên, bấm Enter cạnh nút Gửi hoặc mở link, PocketPane hiện hộp hỏi trên PC. Không trả lời trong 50 giây là không cho. Mỗi trang web chỉ hỏi một lần trong một cuộc trò chuyện. Cách này dựa vào chữ trên nút (tiếng Việt và tiếng Anh), nên không nhận ra thao tác vuốt để xóa, dòng bấm vào là gọi (như Gần đây trong app Điện thoại) hay nút tiếng khác: hãy nhìn khi AI làm.
- **Nhanh hơn:** AI đọc màn hình bằng chữ (dưới 1 giây) và chỉ chụp ảnh khi cần. Khi cửa sổ đang hiện iPhone, ảnh lấy ngay từ hình trong cửa sổ, không đợi iPhone gửi ảnh gốc 8 MB. Ảnh đi thẳng giữa hai tiến trình của cùng tài khoản Windows, có khóa, không ghi ra đĩa.
- **Nhiều nút trùng tên:** AI không bấm nút nào mà nhận danh sách các nút đó, rồi phải nói rõ bấm nút thứ mấy.
- **Các bước đã lưu:** nhờ AI *nhớ cách làm này* thì nó lưu các bước vào `routines.json` sau khi bạn bấm OK. Chữ đã gõ không được lưu. Mỗi nút được tìm theo tên; bước bấm theo vị trí phải thấy đúng màn hình trước đó, nếu không thì dừng. Khi chạy lại, nút Gửi, Mua, Xóa... vẫn hỏi bạn.

## Điều khiển từ thiết bị khác: chi tiết

| Cách nối | Khi nào dùng | Cần biết |
|---|---|---|
| **Từ bất cứ đâu, qua Internet** | Hai máy ở hai mạng khác nhau | Đi qua đường hầm miễn phí của Cloudflare (trycloudflare.com), theo điều khoản của họ, không cam kết luôn hoạt động. Lần đầu PocketPane tải `cloudflared` (56 MB) từ GitHub của Cloudflare và kiểm tra đúng tệp trước mỗi lần chạy |
| **Cùng Wi-Fi** | Hai máy cùng mạng | Độ trễ thấp nhất, dữ liệu không ra ngoài. Trình duyệt cảnh báo chứng chỉ một lần vì chứng chỉ do PC tự tạo |

- **Cho phép:** mỗi mã QR chỉ cho một thiết bị vào, trong 10 phút. PC hiện hộp hỏi kèm số 4 chữ số; chỉ bấm **Cho phép** khi số đó giống số trên thiết bị kia. Không ai xem hay chạm được gì trước khi bạn bấm.
- **Khi bạn vắng nhà:** chọn *Tôi không ngồi ở PC này* để dùng mã PIN 6 số thay cho hộp hỏi. Sai 5 lần thì phiên tự kết thúc. PC phải đang thức.
- **Đang bị điều khiển:** PC luôn hiện thanh đỏ ở mép trên. Bấm **Kết thúc** hoặc **Ctrl+Alt+End** là ngắt ngay.
- **Điều khiển PC bằng ngón tay:** chạm = nhấp; giữ hoặc chạm hai ngón = chuột phải; vuốt = cuộn; chạm rồi kéo ngay = kéo thả; chụm = phóng to. Nút **Bàn di** đổi sang kiểu bàn di chuột.
- **Mã hóa:** hình và thao tác được mã hóa riêng giữa PC và trình duyệt. Tuy vậy trang web được gửi qua Cloudflare, nên bạn vẫn phải tin rằng họ không sửa trang.
- **Chưa làm được:** nghe tiếng; điều khiển màn hình khóa, hộp hỏi quyền quản trị (UAC) và cửa sổ chạy bằng quyền quản trị (gồm Task Manager); chọn màn hình thứ hai.

## Chép ảnh qua cáp: chi tiết

Cắm cáp, mở khóa iPhone rồi chọn **Chép ảnh từ iPhone (qua cáp)...**. Danh sách chọn sẵn những ảnh, video chưa có trên PC; có thể đổi sang 7 ngày, 30 ngày, tất cả, hoặc tự chọn bằng `Ctrl`, `Shift` + bấm. Tệp gốc được chép vào `Pictures\PocketPane\From iPhone\<năm-tháng>` và giữ nguyên ngày giờ.

- Không cần Chế độ nhà phát triển, không cần bật điều khiển, dùng được trên mọi iOS. PocketPane chỉ đọc, không xóa hay sửa gì trên iPhone.
- Ảnh, video đã chỉnh sửa được chép cả hai bản: bản gốc và bản đã chỉnh (tên `IMG_E...`).
- Hai ảnh trùng tên và dung lượng vẫn được chép đủ cả hai nếu chụp cách nhau từ 1 giây. Riêng ổ định dạng FAT chỉ ghi giờ chính xác tới 2 giây, nên hai ảnh như vậy trong vòng 2 giây bị coi là một.
- Dừng giữa chừng hoặc rút cáp thì tệp đang chép dở bị bỏ, tệp đã xong được giữ và lần sau không chép lại.
- Ảnh chỉ còn trên iCloud (bật *Tối ưu hóa dung lượng*) không có trong máy nên không hiện: hãy mở ảnh đó trên iPhone trước.

## Quay màn hình: chi tiết

Nhấn `Ctrl+R` (hoặc nhấp chuột phải > **Quay màn hình**) để ghi lại màn hình đang phản chiếu cùng âm thanh vào `Videos\PocketPane\iPhone <ngày> <giờ>.mp4`. Thanh công cụ phía trên sẽ hiện `REC m:ss`, và khi thanh công cụ ẩn đi vẫn có một chấm đỏ nhỏ ở góc cửa sổ. Nhấn `Ctrl+R` lần nữa để hoàn tất file quay; một thông báo hiện ra, bấm vào để mở thư mục. Nếu file không ghi xong được (ví dụ ổ đĩa đầy), thông báo ghi **Quay bị lỗi** kèm lý do. Tham số `--record` cho phép tự động quay ngay khi mở ứng dụng.

Do iOS chỉ gửi khung hình khóa (keyframe) đầy đủ lúc mới bắt đầu phản chiếu, bộ ghi hình sẽ mã hóa lại các khung hình đã giải mã (chuẩn H.264, `libx264` chế độ `"ultrafast"`, tối đa 30 fps) thay vì chép nguyên luồng gốc. Nếu cấu hình PC không theo kịp, một số khung hình ghi sẽ được bỏ qua để không làm trễ hình ảnh phản chiếu trực tiếp. Khi xoay ngang/dọc iPhone, file hiện tại sẽ được đóng lại an toàn và ứng dụng tự tách sang phần mới `... (2).mp4` vì một luồng video MP4 không thể đổi kích thước khung hình giữa chừng.

## Bảng tra cứu đầy đủ

### Chuột khi tắt điều khiển

| Thao tác | Tác dụng |
|---|---|
| Kéo chuột trái ở bất kỳ đâu | Di chuyển cửa sổ |
| Nhấp đúp chuột (Double-click) | Chuyển đổi giữa kích thước lớn và bình thường (thoát toàn màn hình nếu đang bật) |
| `Ctrl` + con lăn chuột | Thay đổi kích thước cửa sổ |
| `Ctrl + Plus` / `Ctrl + Minus` | Thay đổi kích thước cửa sổ |
| Nhấp chuột phải | Mở menu tùy chọn |

### Chuột và bàn phím khi bật điều khiển

Các thao tác dưới đây có hiệu lực khi điều khiển đã **sẵn sàng** (nút bàn tay màu xanh lá) và màn hình iPhone đang hiển thị. Khi cửa sổ đang ở màn hình chờ, kéo chuột vẫn dùng để di chuyển cửa sổ.

| Thao tác trên vùng màn hình điện thoại | Phản hồi trên iPhone |
|---|---|
| Nhấp chuột (Click) | Chạm (Tap). Với iOS 26 trở xuống, lệnh được gửi sau khoảng 0,2 giây để phân biệt với thao tác nhấp đúp |
| Nhấn giữ từ 0,5 giây trở lên mà không di chuột | Nhấn giữ (Long press) |
| Kéo chuột (Drag) | Vuốt (Swipe). iOS 27+: iPhone chạy theo tay ngay. iOS 26 trở xuống: lệnh được gửi khi nhả chuột với thời lượng tương ứng thời gian kéo (giới hạn từ 0,06 – 1,5 giây) |
| Nhấp đúp chuột (Double-click) | Chạm đúp (Double tap – hai lần chạm được gửi cùng lúc để ứng dụng nhận diện đúng cử chỉ) |
| Con lăn chuột | Cuộn trang (Scroll). Các nấc lăn trong khoảng 120 ms được gộp thành một lần cuộn mượt |
| Gõ bàn phím | Nhập văn bản. Ký tự được đệm trong khoảng 80 ms; hỗ trợ `Backspace` và `Enter`. Tương thích tốt với các bộ gõ tiếng Việt (Unikey, Microsoft Vietnamese Telex) cũng như bộ gõ Trung/Nhật (IME) |
| Nhấp chuột giữa | Nút Home |
| Nút Back bên hông chuột | Quay lại (vuốt từ mép trái màn hình) |
| Kéo từ **viền ngoài** hình iPhone vào trong | Vuốt từ mép: từ dưới lên về màn hình chính (kéo lên rồi giữ để chuyển ứng dụng), từ trái sang để quay lại. Không cần nhấn đúng sát mép |
| Nhấp **thanh ngang** dưới hình iPhone | Màn hình chính |
| 3 nút dưới nút bàn tay, ở cánh phải | Quay lại, Màn hình chính, Trình chuyển đổi ứng dụng |
| Phím mũi tên, `Tab`, `Esc`, `Delete`, `Home`, `End` (iOS 27+) | Như bàn phím nối với iPhone; giữ `Shift` để chọn chữ, `Ctrl` + trái/phải để nhảy từng từ |
| Thả một link từ trình duyệt của PC vào cửa sổ (iOS 27+) | Mở link đó trên iPhone |
| Kéo thanh công cụ trên cùng, hoặc `Alt` + kéo ở bất kỳ đâu | Di chuyển cửa sổ |
| `Ctrl` + con lăn chuột | Thay đổi kích thước cửa sổ |
| `Ctrl` + kéo chuột | Hai ngón tay đối xứng qua giữa màn hình: kéo ra xa giữa để phóng to, kéo vào để thu nhỏ, kéo vòng quanh để xoay. Với iOS 26 trở xuống, lệnh được gửi khi nhả chuột |

Mỗi cú chạm hoặc nhấn giữ sẽ hiển thị hiệu ứng vòng tròn lan tỏa mờ dần tại điểm chạm; thao tác vuốt sẽ hiển thị đường kẻ mờ dần từ điểm đầu tới điểm cuối.

### Tất cả phím tắt

| Phím tắt | Tác dụng |
|---|---|
| `Ctrl + H` | Màn hình chính (Home) |
| `Ctrl + J` | Trình chuyển đổi ứng dụng (App Switcher) |
| `Ctrl + B` | Quay lại (vuốt từ mép trái) |
| `Ctrl + O` | Mở ứng dụng hoặc link trên iPhone: gõ vài chữ của tên (không cần dấu) rồi `Enter`. Link đang chép trên PC hiện sẵn ở đầu danh sách (iOS 27+) |
| `Ctrl + T` | Lấy chữ đang hiện trên màn hình iPhone để chép, kể cả ở ứng dụng không cho chọn chữ (iOS 27+) |
| `Ctrl + K` | Tìm kiếm Spotlight |
| `Ctrl + N` | Trung tâm thông báo (Notification Center) |
| `Ctrl + Shift + N` | Trung tâm điều khiển (Control Center) |
| `Ctrl + L` | Khóa màn hình iPhone |
| `Ctrl + V` | Nhập văn bản từ clipboard của PC vào ô đang chọn trên iPhone (tối đa 2000 ký tự). Clipboard đang giữ ảnh thì dán ảnh (iOS 27+) |
| `Ctrl + C` | Chép chữ đang chọn trên iPhone sang clipboard của PC (iOS 27+) |
| `Ctrl + A` / `Ctrl + X` / `Ctrl + Z` | Chọn hết / cắt / hoàn tác trên iPhone (iOS 27+) |
| `Ctrl + Up` / `Ctrl + Down` | Tăng / giảm âm lượng iPhone |
| `Ctrl + M` | Tắt / bật tiếng phát trên PC |
| `Ctrl + U` | Bật / tắt điều khiển |
| `Ctrl + S` | Lưu ảnh chụp màn hình (độ phân giải gốc của iPhone) |
| `Ctrl + Shift + S` | Sao chép ảnh chụp màn hình vào clipboard |
| `Ctrl + R` | Bắt đầu / dừng quay màn hình ra file MP4 |
| `Ctrl + ,` | Mở cửa sổ Cài đặt |
| `Ctrl + I` | Hiện / ẩn bảng thông số luồng phát |
| `F11` (`Esc` để thoát) | Chế độ toàn màn hình |
| `Ctrl + Plus` / `Ctrl + Minus` | Thay đổi kích thước cửa sổ |

Các thao tác *Home, App Switcher, Back, Spotlight, Notification Center, Control Center, Lock, Paste* và *âm lượng iPhone* tác động trực tiếp lên điện thoại nên chỉ hoạt động khi điều khiển đã sẵn sàng. Với *App Switcher*, ứng dụng sẽ vuốt từ cạnh dưới lên và giữ đối với iPhone dùng Face ID, hoặc nhấn đúp nút Home đối với iPhone có nút Home vật lý.

Tổ hợp `Ctrl` + con lăn chuột phóng to/thu nhỏ theo tỷ lệ quãng lăn (khoảng 6% mỗi khấc), nên thao tác cuộn mượt trên touchpad cũng thay đổi kích thước cửa sổ rất mượt.

### Từng mục trong menu chuột phải

| Mục menu | Tác dụng |
|---|---|
| `Điều khiển iPhone` | Bật hoặc tắt điều khiển iPhone (dạng đánh dấu chọn) |
| `Cài đặt điều khiển iPhone...` | Mở cửa sổ hướng dẫn và kiểm tra từng bước thiết lập điều khiển |
| `Màn hình chính`, `Chuyển ứng dụng`, `Quay lại`, `Tìm kiếm (Spotlight)`, `Trung tâm thông báo`, `Trung tâm điều khiển`, `Khóa màn hình` | Gửi thao tác tương ứng sang iPhone (khi đang bật điều khiển) |
| `Tăng âm lượng` / `Giảm âm lượng` | Tăng / giảm âm lượng iPhone |
| `Dán từ PC` | Nhập nội dung clipboard trên PC sang iPhone |
| `Chép ảnh từ iPhone (qua cáp)...` | Chép ảnh, video từ iPhone qua cáp |
| `Luôn nổi trên cùng` | Giữ cửa sổ luôn nổi trên các cửa sổ khác |
| `Âm thanh` | Phát âm thanh từ iPhone ra loa PC |
| `Toàn màn hình` | Chế độ toàn màn hình (`F11`) |
| `Kích thước` | Chọn kích thước cửa sổ: Small (Nhỏ), Medium (Vừa) hoặc Large (Lớn) |
| `Chất lượng hình` | Chọn chất lượng 720p / 1080p / 1440p và 30 / 60 fps; có hiệu lực từ lần kết nối tiếp theo |
| `Hiện thông số hình` | Hiển thị độ phân giải, fps, bitrate, số khung hình đã giải mã và bị rớt |
| `Độ trong suốt` | Độ trong suốt của cửa sổ: 100%, 90%, 75% hoặc 50% |
| `Không cho PC ngủ khi đang phản chiếu` | Ngăn Windows tự ngủ khi đang nhận hình (mặc định bật) |
| `Mở cùng Windows` | Khởi động ẩn dưới khay hệ thống khi đăng nhập Windows; tự hiện cửa sổ khi iPhone kết nối |
| `Lưu ảnh màn hình` / `Chép ảnh màn hình` | Lưu ảnh vào `Pictures\PocketPane` / sao chép vào clipboard |
| `Quay màn hình` | Quay video kèm âm thanh vào `Videos\PocketPane` (định dạng MP4) |
| `Đổi tên PC...` | Đổi tên máy tính hiển thị trong mục Phản chiếu màn hình trên iPhone. Tên quá dài (hơn khoảng 40 chữ có dấu) được cắt bớt, vì iPhone sẽ không thấy máy |
| `Hiện trong Phản chiếu màn hình` | Bỏ chọn để ẩn PC khỏi các thiết bị iPhone (phiên đang kết nối vẫn tiếp tục chạy) |
| `iPhone được phép` | Bật `Chỉ iPhone được phép mới kết nối được` để chỉ iPhone bạn đã duyệt mới chiếu được (mặc định tắt). iPhone lạ bị từ chối, PC hỏi bạn có cho phép không; cho phép xong thì chọn lại PC trên iPhone. Đây là lớp chặn người lạ và bấm nhầm trong cùng mạng, không thay được mật khẩu |
| `Mở thư mục ảnh và video` | Mở thư mục chứa ảnh chụp hoặc video vừa quay |
| `Mở nhật ký` | Mở file nhật ký `%LOCALAPPDATA%\PocketPane\pocketpane.log` |
| `Cài đặt...` | Mở cửa sổ Cài đặt: gom các mục bật tắt ở trên vào một chỗ, và chọn một thư mục chung để lưu ảnh, video và tệp nhận được. Đổi là có hiệu lực ngay |
| `Thoát` | Thoát ứng dụng |

Nếu bộ điều khiển gặp lỗi, ứng dụng sẽ hiển thị hộp thoại thông báo không chặn giao diện mang tiêu đề **"Điều khiển iPhone"** kèm nội dung chi tiết, đồng thời cập nhật trạng thái trên thanh công cụ phía trên.

### Hai thông báo hiếm gặp

- **Không giải mã được hình** (*Could not decrypt the video*): tắt phản chiếu trên iPhone rồi nối lại. Vẫn bị thì gửi kèm nhật ký khi báo lỗi.
- **iPhone đang khóa** (*iPhone is locked*): mở khóa iPhone, hình tự chạy tiếp.

## Giới hạn

- **Không phản chiếu được nội dung có bảo vệ bản quyền (DRM).** Các ứng dụng sử dụng DRM (như Netflix, Apple TV,...) sẽ hiển thị màn hình đen. Đây là cơ chế chặn từ phía iPhone chứ không phải do phần mềm nhận.
- **Độ phân giải.** Mặc định ứng dụng yêu cầu luồng hình cao 1080 pixel từ iPhone. Để thử hình ảnh sắc nét hơn, bạn có thể chọn trong menu *Chất lượng hình* hoặc thoát ứng dụng, đặt `"height": 1440` trong `%LOCALAPPDATA%\PocketPane\settings.json` rồi mở lại. Nếu iPhone không kết nối được ở mức này, hãy đưa về lại `1080`.
- **Độ trễ điều khiển (iOS 26 trở xuống).** Mỗi thao tác điều khiển là một truy vấn HTTP gửi tới WebDriverAgent nên sẽ có độ trễ khoảng 100–200 ms trước khi iPhone phản hồi. Cú nhấp chuột đơn cũng chờ thêm khoảng 0,2 giây để phân biệt với nhấp đúp.
- **Không kéo theo thời gian thực (iOS 26 trở xuống).** Cử chỉ vuốt chỉ được gửi đi sau khi bạn nhả nút chuột, do đó bạn không thể vừa kéo một biểu tượng vừa nhìn nó di chuyển theo con trỏ chuột, hoặc dùng để vẽ tay trực tiếp.
- **Điều khiển cần thiết lập một lần.** Cắm cáp USB và bật Chế độ nhà phát triển. iOS 26 trở xuống cần thêm WDA cài qua Sideloadly (ký lại mỗi 7 ngày nếu dùng Apple ID miễn phí).
- **Hai iPhone cùng lúc.** Khi cửa sổ chiếu máy này mà điều khiển đang nối máy khác, PocketPane khóa thao tác. Hai máy được phân biệt bằng tên, nên hai iPhone trùng tên thì không phân biệt được.

## Tệp cấu hình

File cấu hình `%LOCALAPPDATA%\PocketPane\settings.json` được tạo tự động trong lần chạy đầu tiên. Các khóa cấu hình hữu ích:

| Khóa | Mặc định | Ý nghĩa |
|---|---|---|
| `name` | tên máy tính | Tên hiển thị trên iPhone trong Phản chiếu màn hình |
| `width`, `height` | `1920`, `1080` | Kích thước luồng video yêu cầu từ iPhone (`height` quyết định độ phân giải) |
| `fps` | `60` | Tốc độ khung hình yêu cầu từ iPhone |
| `audio` | `true` | Phát âm thanh của iPhone trên PC |
| `speaker` | trống | Loa phát tiếng iPhone, theo tên của Windows (31 ký tự đầu). Để trống: theo loa của Windows |
| `always_on_top` | `false` | Giữ cửa sổ luôn nổi trên các cửa sổ khác |
| `opacity` | `1.0` | Độ trong suốt của cửa sổ (`0.3` – `1.0`) |
| `folder` | trống | Một thư mục chung để lưu ảnh, video và tệp nhận được. Để trống: `PocketPane` trong Pictures, Videos và Downloads |
| `keep_awake` | `true` | Giữ PC không tự ngủ trong khi đang phản chiếu |
| `auto_connect` | `true` | Tự nối với iPhone đã dùng trước đó (iOS 27+) |
| `camera_lets_go` | `true` | Mở Camera trên iPhone thì ngắt điều khiển (iOS 27+) |
| `notifications` | `true` | Hiện thông báo iPhone trên PC (iOS 27+) |
| `only_allowed` | `false` | Chỉ iPhone đã cho phép mới chiếu được lên PC. iPhone lần đầu phải nhập mã 4 số hiện trên PC (SRP-6a), sau đó app nhận ra máy bằng khóa của nó (`paired_keys`), không bằng mã thiết bị. Nhập sai 5 lần liền thì phải đợi 5 phút |
| `language` | trống | `vi` hoặc `en`. Để trống: theo Windows |

File này cũng lưu vị trí cửa sổ và danh tính của thiết bị nhận (địa chỉ MAC ngẫu nhiên cùng khóa Ed25519). File cũng giữ mã bản quyền và danh sách iPhone được phép. Hãy thoát ứng dụng trước khi sửa. Nếu file bị hỏng, ứng dụng dùng cài đặt mặc định và giữ bản hỏng ở `settings.json.broken` để bạn lấy lại mã bản quyền.

Xóa file này sẽ đặt lại toàn bộ cài đặt về mặc định và iPhone sẽ coi PC như một thiết bị nhận mới. Trong lần khởi chạy đầu tiên, nếu tìm thấy cài đặt cũ của ứng dụng gốc "iPhone Mirror" (`%LOCALAPPDATA%\iPhoneMirror\settings.json`), PocketPane sẽ tự động sao chép sang để iPhone vẫn nhận diện quen thuộc như cũ.

## Cơ chế hoạt động

- **Quảng bá dịch vụ (Discovery).** Ứng dụng quảng bá dịch vụ `_airplay._tcp` và `_raop._tcp` qua giao thức mDNS (`python-zeroconf`) kèm các bản ghi TXT mô phỏng Apple TV, giúp iPhone hiển thị PC trong mục Phản chiếu màn hình. Cứ 10 giây ứng dụng kiểm tra địa chỉ mạng một lần, đổi thì quảng bá lại.
- **Kết nối điều khiển phiên.** Máy chủ RTSP bất đồng bộ (`asyncio`) trên cổng TCP `7000` xử lý `GET /info`, sau đó thực hiện ghép đôi AirPlay (`pair-setup` và `pair-verify`) bằng chữ ký số Ed25519 và trao đổi khóa X25519.
- **FairPlay.** Quá trình `fp-setup` thực hiện bắt tay FairPlay SAP. Một bản chuyển đổi thuần Python từ mã nguồn mở *playfair* sẽ giải bọc khóa phiên AES 16-byte được iPhone mã hóa FairPlay gửi sang trong bước `SETUP`.
- **Video.** Luồng hình ảnh phản chiếu là H.264 truyền qua TCP, mã hóa bằng AES-128-CTR với khóa dẫn xuất từ khóa FairPlay và khóa chung `pair-verify`. PyAV (FFmpeg) giải mã ở luồng nền và co giãn khung hình khớp chính xác với kích thước điểm ảnh thực của cửa sổ. Luồng HEVC của iOS 27 (1320×2868) được giải mã trên card đồ họa (DXVA2); card không làm được thì bộ xử lý làm.
- **Âm thanh.** Chuẩn AAC-ELD truyền qua RTP/UDP, mã hóa AES-CBC, được giải mã bằng PyAV và phát ra loa qua thư viện `sounddevice` (WASAPI, không mở được thì MME). Bộ đệm bắt đầu ở 40 ms, tự tăng khi mạng chập chờn, và cứ nửa giây bỏ phần thừa để một lần Wi-Fi khựng không làm tiếng trễ mãi.
- **Giao diện cửa sổ.** PySide6 (Qt) vẽ cửa sổ không viền, nền trong suốt, bo góc tròn cùng khung máy, màn hình chờ và thanh nút bấm điều khiển.
- **iOS 27 trở lên.** `pymobiledevice3` mở đường hầm CoreDevice tới iPhone qua cáp hoặc Wi-Fi. Hình, tiếng và thao tác đi thẳng trong đường hầm đó, không qua AirPlay hay WebDriverAgent. Khi iPhone đó gửi tiếng qua AirPlay, tiếng của đường hầm bị bỏ để không phát trùng. Khi iPhone kết thúc AirPlay (người dùng chọn *Loa iPhone*), PC tự tắt tiếng cho đến khi bật lại hoặc iPhone chọn lại PC.
- **Điều khiển USB (iOS 26 trở xuống).** `pymobiledevice3` tìm iPhone qua `usbmux`, kiểm tra Developer Mode, gắn Developer Disk Image, khởi chạy WebDriverAgent dưới dạng bài kiểm thử XCUITest (trên iOS 17+ đi qua userspace tunnel) và chuyển tiếp một cổng nội bộ trên PC vào cổng `8100` của WDA. Thao tác chuột và bàn phím được chuyển thành các lời gọi HTTP tới WDA (chạm, vuốt, nhập chữ, bấm nút cứng).

## Ra bản mới

1. Sửa số trong `iphone_mirror/__init__.py`, ví dụ `1.1.0`, rồi gộp vào `main`.
2. Trên `main`: `git tag -a v1.1.0 -m "Có gì mới..."` và `git push origin v1.1.0`. Người dùng đọc đúng đoạn chữ này trong app.

`.github/workflows/release.yml` dựng app và đăng `PocketPane.zip` lên Releases. Từ đó các máy tự thấy trong vòng 6 giờ. App đối chiếu SHA-256 mà GitHub ghi cho tệp, giải nén vào `.update` cạnh app, rồi bản mới chờ bản cũ đóng, đổi tệp và mở lại. Đổi không được (thư mục bị khóa, hết chỗ) thì trả tệp cũ về như trước.

## Phát triển

Sử dụng môi trường ảo của ứng dụng (`%LOCALAPPDATA%\PocketPane\venv\Scripts\python.exe`) hoặc bất kỳ bản Python 3.12+ nào đã cài `requirements.txt`, và chạy các lệnh từ thư mục gốc của kho mã nguồn:

```bat
rem Chạy toàn bộ kiểm thử (cần: pip install pytest)
python -m pytest tests

rem Chạy bộ kiểm thử FairPlay (đối chiếu với 21 phiên ghi mẫu)
python tests/test_fairplay.py

rem Kiểm thử client WebDriverAgent
python tests/test_wda.py

rem Mô phỏng toàn bộ phiên AirPlay mà không cần iPhone thật hay mạng Wi-Fi:
rem thiết bị nhận chỉ lắng nghe trên 127.0.0.1:7100 và không phát mDNS
python -m iphone_mirror --local
rem Mở cửa sổ dòng lệnh thứ hai: chạy iPhone giả lập thực hiện ghép đôi, FairPlay
rem rồi truyền luồng video H.264 mã hóa cùng âm báo AAC (tham số: host port số_giây)
python tools/fake_iphone.py 127.0.0.1 7100
```

Cờ `--local` cũng bỏ qua kiểm tra chạy đơn phiên (single-instance) và dùng file cấu hình tách biệt, nhờ đó có thể chạy song song với ứng dụng PocketPane bình thường. Các tùy chọn dòng lệnh khác:

| Tùy chọn | Ý nghĩa |
|---|---|
| `--port N` | Cổng RTSP (mặc định `7000`, hoặc `7100` khi dùng `--local`) |
| `--control` | Tự động bật điều khiển iPhone ngay khi mở |
| `--record` | Tự động quay màn hình lưu vào `Videos\PocketPane` ngay khi mở |
| `--tray` | Khởi động ẩn dưới khay hệ thống; chỉ hiện cửa sổ khi có iPhone kết nối |
| `--grab DIR` | Lưu ảnh chụp PNG của cửa sổ mỗi 2 giây vào thư mục `DIR` |
| `--quit-after N` | Tự động thoát sau `N` giây |

### Cho AI khác dùng iPhone (MCP)

`mcp.bat` chạy máy chủ MCP qua stdio, để Claude Code hay ứng dụng AI khác điều khiển iPhone. Ví dụ với Claude Code:

```bat
claude mcp add pocketpane -- cmd /c C:\Apps\pocketpane\mcp.bat
```

Chỉ cần phần này thì dùng bản tách riêng, gọn hơn: [pocketpane-mcp](https://github.com/HienPhuong99/pocketpane-mcp).

### Khóa bản quyền

Ứng dụng yêu cầu nhập khóa kích hoạt (license key) trong lần mở đầu tiên và lưu vào `settings.json` (chế độ `--local` không yêu cầu khóa). Để tạo khóa mới, chạy lệnh:

```bat
.venv\Scripts\python tools\make_key.py "Tên người dùng" --days 365
```

(tham số `--days` là tùy chọn; nếu bỏ qua, khóa sẽ có hiệu lực vĩnh viễn). Khóa được ký bằng khóa bí mật lưu tại `%USERPROFILE%\.pocketpane\signing.key`; ứng dụng chỉ chứa khóa công khai tương ứng (`PUBLIC_KEY` trong `iphone_mirror/license.py`). Hãy sao lưu file khóa bí mật này cẩn thận và không đưa vào kho mã nguồn. Khóa bản quyền không khóa cứng theo từng máy PC, và vì mã nguồn mở nên người nắm mã nguồn có thể gỡ bỏ bước kiểm tra này nếu muốn.

### Đóng gói bản chạy độc lập

Script `build.bat` đóng gói ứng dụng bằng [PyInstaller](https://pyinstaller.org) vào thư mục `dist\PocketPane` để chạy trực tiếp trên các máy tính không cài Python:

- `PocketPane.exe`: ứng dụng chính (không hiện cửa sổ console),
- `pocketpane-control.exe`: công cụ dòng lệnh hỗ trợ điều khiển (cú pháp giống hệt `control.bat`); ứng dụng chính cũng gọi file này để chạy `pymobiledevice3`,
- `_internal\`: chứa Python runtime và các thư viện đi kèm.

Quá trình build yêu cầu có sẵn Python 3.12+ trong `PATH` và sẽ tự tạo môi trường riêng tại `.venv`. Sau khi đóng gói xong, script tự động kiểm tra sự hiện diện của plugin nền tảng Qt cũng như mọi lệnh con `pymobiledevice3` mà ứng dụng sử dụng. Bản build hiện chưa được ký số (code signing) và chưa kèm bộ cài đặt riêng.

Công cụ `tools/gen_fairplay.py` dùng để sinh lại hai file `iphone_mirror/fairplay/_tables.py` và `_garble.py` từ mã nguồn C *playfair* đi kèm trong UxPlay:

```bat
python tools/gen_fairplay.py duong\dan\toi\UxPlay\lib
```

### Cấu trúc thư mục

| Đường dẫn | Nội dung |
|---|---|
| `iphone_mirror/airplay.py` | Máy chủ RTSP, thiết lập phiên kết nối, lớp `Receiver` |
| `iphone_mirror/pairing.py` | Ghép đôi AirPlay (`pair-setup` / `pair-verify`) |
| `iphone_mirror/fairplay/` | Giao thức FairPlay SAP thuần Python (chuyển từ *playfair*) |
| `iphone_mirror/video.py` | Giải mã luồng phản chiếu và giải mã video H.264 |
| `iphone_mirror/audio.py` | Giải mã âm thanh RTP, giải mã AAC và phát ra loa |
| `iphone_mirror/discovery.py` | Quảng bá dịch vụ qua mDNS |
| `iphone_mirror/config.py` | Quản lý cấu hình và danh tính thiết bị nhận |
| `iphone_mirror/ui.py` | Giao diện cửa sổ hình chiếc iPhone |
| `iphone_mirror/settings_window.py` | Cửa sổ Cài đặt |
| `iphone_mirror/photos.py` | Chép ảnh, video từ iPhone qua cáp |
| `iphone_mirror/record.py` | Ghi màn hình và âm thanh ra file MP4 |
| `iphone_mirror/update.py` | Tìm bản mới trên GitHub, báo và tự thay tệp của app |
| `iphone_mirror/autostart.py` | Khởi động cùng Windows (khóa registry `HKCU\...\Run`, tự cập nhật khi đổi chỗ thư mục) |
| `pocketpane.pyw` | Trình khởi chạy không console hoạt động từ mọi thư mục (dùng cho Start with Windows) |
| `iphone_mirror/control/` | Điều khiển iPhone: nối trực tiếp cho iOS 27+ (`live.py`, `native.py`), WebDriverAgent cho iOS cũ (`wda.py`, `usb.py`), kiểm tra thiết lập (`setup.py`) |
| `iphone_mirror/ai.py` | Ô *Nhờ AI* |
| `iphone_mirror/remote/` | Điều khiển từ thiết bị khác bằng mã QR |
| `iphone_mirror/share.py` | Gửi tệp qua lại giữa PC và iPhone |
| `iphone_mirror/launcher.py` | Cửa sổ mở ứng dụng, link và lấy chữ trên màn hình |
| `iphone_mirror/toast.py` | Thông báo trên Windows |
| `iphone_mirror/lang.py` | Bản dịch tiếng Việt |
| `iphone_mirror/mcp_server/` | Máy chủ MCP cho AI bên ngoài |
| `iphone_mirror/setup_window.py` | Cửa sổ hướng dẫn từng bước *Cài đặt điều khiển iPhone* |
| `build.bat`, `pocketpane.spec`, `pocketpane_control.py` | Đóng gói bản chạy độc lập (PyInstaller) và điểm vào console |
| `tests/` | Bộ kiểm thử FairPlay, WDA, ghi hình và giao diện (`python -m pytest tests`) |
| `tools/` | Thử cả ứng dụng trên iPhone thật bằng một lệnh (`tools/try_iphone.py`, cách dùng ở đầu tệp), giả lập iPhone, trình tạo bảng FairPlay, công cụ đo hiệu năng vẽ và giải mã |

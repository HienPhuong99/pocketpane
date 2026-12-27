"""The window's texts in Vietnamese. They are English in the code; t() is called where they are shown.
{} stands for a part that changes: a name, a number, an error. A text that is missing here stays English."""
import re

VI = {
    # top bar, messages
    "Control on": "Đang điều khiển",
    "Starting control...": "Đang bật điều khiển...",
    "Control error": "Lỗi điều khiển",
    "Control error: {}": "Lỗi điều khiển: {}",
    "Looking for the iPhone (cable or the same Wi-Fi)...": "Đang tìm iPhone (qua cáp hoặc cùng Wi-Fi)...",
    "Looking for WebDriverAgent...": "Đang tìm WebDriverAgent...",
    "Full screen - Esc stops the AI, F11 leaves": "Toàn màn hình - Esc dừng AI, F11 thoát",
    "Full screen - press F11 or Esc to leave": "Toàn màn hình - Esc hoặc F11 để thoát",
    "Starts with Windows, in the tray": "Sẽ mở cùng Windows, nằm ở khay hệ thống",
    "Does not start with Windows": "Không mở cùng Windows",
    "{} is allowed - connect it again": "Đã cho phép {} - hãy kết nối lại",
    "Only allowed iPhones can connect": "Chỉ iPhone đã cho phép mới kết nối được",
    "Any iPhone on this network can connect": "Mọi iPhone trong mạng này đều kết nối được",
    "Removed - it has to be allowed again": "Đã xóa - lần sau phải cho phép lại",
    "Applies the next time the iPhone connects": "Có hiệu lực từ lần kết nối sau",
    "This PC is not connected to a network": "PC chưa kết nối mạng",
    "Opened on the iPhone": "Đã mở trên iPhone",
    "iPhone control is not available": "Không dùng được điều khiển iPhone",
    "iPhone control is still starting...": "Điều khiển iPhone đang bật...",
    "Turn on iPhone control first (Ctrl+U)": "Hãy bật điều khiển iPhone trước (Ctrl+U)",
    "Copying needs iOS 27 or later": "Cần iOS 27 trở lên để sao chép",
    "This needs iOS 27 or later": "Cần iOS 27 trở lên",
    "Copied to the PC: {}": "Đã chép sang PC: {}",
    "The cable is in: switching to it...": "Đã cắm cáp: đang chuyển sang cáp...",
    "The cable is out: switching to Wi-Fi...": "Đã rút cáp: đang chuyển sang Wi-Fi...",
    "No text was copied on the iPhone": "iPhone chưa chép chữ nào",
    "The clipboard has no text": "Clipboard không có chữ",
    "Only the first {} characters are pasted": "Chỉ dán {} ký tự đầu",
    "Shown in Screen Mirroring": "Đang hiện trong Phản chiếu màn hình",
    "Hidden from Screen Mirroring": "Đã ẩn khỏi Phản chiếu màn hình",
    "Sound off": "Đã tắt tiếng",
    "Sound on the iPhone. Ctrl+M: here too": "Tiếng ở iPhone. Ctrl+M: cả PC",
    "Sound on": "Đã bật tiếng",
    "Nothing to capture yet": "Chưa có hình để chụp",
    "Could not save the screenshot": "Không lưu được ảnh",
    "Screenshot copied to the clipboard": "Đã chép ảnh vào clipboard",
    "Recording - press Ctrl+R to stop": "Đang quay - nhấn Ctrl+R để dừng",
    "Nothing was recorded": "Chưa quay được gì",
    "Screenshot saved": "Đã lưu ảnh",
    "Recording saved": "Đã lưu video",
    "Click to open the folder": "Bấm để mở thư mục",
    "Recording stopped": "Đã dừng quay",
    "Control is off: it is connected to {}, not to this iPhone":
        "Tạm khóa điều khiển: đang nối với {}, không phải iPhone này",
    "Recording failed: {}": "Quay bị lỗi: {}",
    "File received": "Đã nhận tệp",
    "Saved: {}": "Đã lưu: {}",
    # what is wrong with the control
    "iPhone control failed.": "Điều khiển iPhone bị lỗi.",
    "Lost connection to WebDriverAgent. Enable control again.": "Mất kết nối với WebDriverAgent. Hãy bật lại điều khiển.",
    "Unexpected error: {}": "Lỗi bất ngờ: {}",
    "Apple's USB service (usbmuxd) is not running.": "Dịch vụ USB của Apple (usbmuxd) chưa chạy.",
    'Install "Apple Devices" from the Microsoft Store (or iTunes), connect the iPhone with a cable and tap "Trust" on '
    'the phone.':
        'Hãy cài "Apple Devices" từ Microsoft Store (hoặc iTunes), cắm cáp iPhone rồi chạm "Tin cậy" trên điện thoại.',
    'No iPhone found on USB. Connect it with a cable, unlock it and tap "Trust".':
        'Không thấy iPhone qua USB. Hãy cắm cáp, mở khóa và chạm "Tin cậy".',
    'The iPhone does not trust this PC yet. Unlock it, tap "Trust" and enter the passcode, then try again.':
        'iPhone chưa tin cậy PC này. Hãy mở khóa, chạm "Tin cậy", nhập mật mã rồi thử lại.',
    'The iPhone refused to trust this PC. Unplug it, plug it back in and tap "Trust".':
        'iPhone đã từ chối tin cậy PC này. Hãy rút cáp, cắm lại rồi chạm "Tin cậy".',
    "The iPhone is locked. Unlock it and try again.": "iPhone đang khóa. Hãy mở khóa rồi thử lại.",
    "pymobiledevice3 is not installed. Run install.bat again.": "Thiếu pymobiledevice3. Hãy chạy lại install.bat.",
    "Developer Mode is off.": "Chế độ nhà phát triển đang tắt.",
    "Run:  {}": "Chạy:  {}",
    "then on the iPhone: Settings > Privacy & Security > Developer Mode > On (the phone restarts).":
        "rồi trên iPhone: Cài đặt > Quyền riêng tư & Bảo mật > Chế độ nhà phát triển > Bật (máy sẽ khởi động lại).",
    "WebDriverAgent is not installed on the iPhone.": "iPhone chưa cài WebDriverAgent.",
    'and install the resulting WebDriverAgentRunner.ipa with Sideloadly using your Apple ID (see README, section '
    '"USB control").':
        "rồi cài file WebDriverAgentRunner.ipa vừa tạo bằng Sideloadly với Apple ID của bạn (xem README).",
    "The iPhone does not trust the developer of WebDriverAgent yet.": "iPhone chưa tin cậy nhà phát triển WebDriverAgent.",
    'On the iPhone open Settings > General > VPN & Device Management, tap your Apple ID, tap "Trust", then try again.':
        'Trên iPhone, mở Cài đặt > Cài đặt chung > Quản lý VPN & Thiết bị, chạm Apple ID của bạn, chạm "Tin cậy" rồi '
        'thử lại.',
    "The WebDriverAgent signature has expired (apps signed with a free Apple ID last 7 days).":
        "Chữ ký WebDriverAgent đã hết hạn (ký bằng Apple ID miễn phí chỉ dùng được 7 ngày).",
    "Install WebDriverAgentRunner.ipa again with Sideloadly.": "Hãy cài lại WebDriverAgentRunner.ipa bằng Sideloadly.",
    "iOS 17.0-17.3 can only be controlled with administrator rights.":
        "iOS 17.0-17.3 chỉ điều khiển được khi có quyền quản trị.",
    'Update the iPhone to iOS 17.4 or later, or run "pymobiledevice3 remote tunneld" as administrator.':
        'Hãy cập nhật iPhone lên iOS 17.4 trở lên, hoặc chạy "pymobiledevice3 remote tunneld" với quyền quản trị.',
    'WebDriverAgent did not start. If the phone shows an "Untrusted Developer" message, trust it in Settings > General '
    '> VPN & Device Management, then try again.':
        'WebDriverAgent không khởi động. Nếu điện thoại báo "Nhà phát triển không đáng tin cậy", hãy tin cậy trong Cài '
        'đặt > Cài đặt chung > Quản lý VPN & Thiết bị rồi thử lại.',
    "The iPhone was not found over Wi-Fi. It must be on the same Wi-Fi network as this PC and awake (unlock it once). "
    "A cable always works.":
        "Không thấy iPhone qua Wi-Fi. iPhone phải cùng Wi-Fi với PC này và đang thức (mở khóa một lần). Dùng cáp thì "
        "luôn được.",
    "WebDriverAgent expires in about {} hours. Install WebDriverAgentRunner.ipa again with Sideloadly before then "
    "(right-click > Set Up iPhone Control).":
        "WebDriverAgent hết hạn sau khoảng {} giờ. Hãy cài lại WebDriverAgentRunner.ipa bằng Sideloadly trước lúc đó "
        "(chuột phải > Cài đặt điều khiển iPhone).",
    "Looking for the iPhone on USB...": "Đang tìm iPhone qua USB...",
    "{} (iOS {}): checking Developer Mode...": "{} (iOS {}): đang kiểm tra Chế độ nhà phát triển...",
    "Mounting the Developer Disk Image (downloaded the first time)...":
        "Đang gắn Developer Disk Image (lần đầu phải tải về)...",
    "Starting WebDriverAgent on the iPhone...": "Đang mở WebDriverAgent trên iPhone...",
    "Waiting for WebDriverAgent to answer...": "Đang chờ WebDriverAgent trả lời...",
    "Could not list the USB devices:": "Không đọc được danh sách thiết bị USB:",
    "Could not read the Developer Mode status:": "Không đọc được trạng thái Chế độ nhà phát triển:",
    "Could not list the apps on the iPhone:": "Không đọc được danh sách ứng dụng trên iPhone:",
    "Could not mount the Developer Disk Image:": "Không gắn được Developer Disk Image:",
    "Could not start pymobiledevice3: {}": "Không chạy được pymobiledevice3: {}",
    "pymobiledevice3 {} timed out": "pymobiledevice3 {} chờ quá lâu",
    "Download failed: {}": "Tải về bị lỗi: {}",
    # instead of the picture
    "iPhone is locked": "iPhone đang khóa",
    "Unlock your iPhone to continue": "Mở khóa iPhone để tiếp tục",
    "Starting...": "Đang khởi động...",
    "Preparing the AirPlay receiver": "Đang chuẩn bị nhận AirPlay",
    "Connecting...": "Đang kết nối...",
    "{} is starting Screen Mirroring": "{} đang bắt đầu phản chiếu",
    "Could not decrypt the video": "Không giải mã được hình",
    "Stop Screen Mirroring and connect again. If it keeps happening, send the log (right-click > Open Log).":
        "Hãy dừng Phản chiếu màn hình rồi kết nối lại. Nếu vẫn bị, hãy gửi nhật ký (chuột phải > Mở nhật ký).",
    "Error": "Lỗi",
    "Hidden": "Đang ẩn",
    "This PC is not shown in Screen Mirroring. Right-click > Visible in Screen Mirroring to show it.":
        "PC này đang ẩn khỏi Phản chiếu màn hình. Chuột phải > Hiện trong Phản chiếu màn hình để hiện lại.",
    "Waiting for iPhone": "Đang chờ iPhone",
    'On your iPhone open Control Center > Screen Mirroring and choose "{}"':
        'Trên iPhone, mở Trung tâm điều khiển > Phản chiếu màn hình rồi chọn "{}"',
    "PC: {}  -  iPhone and PC must be on the same Wi-Fi": "PC: {}  -  iPhone và PC phải cùng Wi-Fi",
    # buttons
    "iPhone control is on - click to turn it off (Ctrl+U)": "Đang điều khiển iPhone - bấm để tắt (Ctrl+U)",
    "iPhone control is starting - click to cancel (Ctrl+U)": "Đang bật điều khiển - bấm để hủy (Ctrl+U)",
    "iPhone control failed - click to try again (Ctrl+U)": "Điều khiển bị lỗi - bấm để thử lại (Ctrl+U)",
    "Control iPhone (Ctrl+U)": "Điều khiển iPhone (Ctrl+U)",
    "Back (Ctrl+B)": "Quay lại (Ctrl+B)",
    "Home (Ctrl+H)": "Màn hình chính (Ctrl+H)",
    "App Switcher (Ctrl+J)": "Chuyển ứng dụng (Ctrl+J)",
    "Ask AI to do this on the iPhone": "Nhờ AI làm việc này trên iPhone",
    "Stop": "Dừng",
    "Always on top": "Luôn nổi trên cùng",
    "Minimize": "Thu nhỏ",
    "Close": "Đóng",
    "Click to close": "Bấm để đóng",
    # menu
    "Control iPhone": "Điều khiển iPhone",
    "Set Up iPhone Control...": "Cài đặt điều khiển iPhone...",
    "Open App or Link...": "Mở ứng dụng hoặc link...",
    "Home": "Màn hình chính",
    "App Switcher": "Chuyển ứng dụng",
    "Back": "Quay lại",
    "Spotlight": "Tìm kiếm (Spotlight)",
    "Notification Center": "Trung tâm thông báo",
    "Control Center": "Trung tâm điều khiển",
    "Lock Screen": "Khóa màn hình",
    "Volume Up": "Tăng âm lượng",
    "Volume Down": "Giảm âm lượng",
    "Paste PC Clipboard": "Dán từ PC",
    "Copy from iPhone": "Chép từ iPhone",
    "Text on the Screen...": "Chữ trên màn hình...",
    "Ask AI With": "Chọn AI",
    "Claude Haiku (uses the least of your plan)": "Claude Haiku (tốn ít hạn mức nhất)",
    "Claude Opus (uses the most)": "Claude Opus (tốn nhiều nhất)",
    "New Conversation": "Cuộc trò chuyện mới",
    "Saved AI Requests": "Yêu cầu AI đã lưu",
    'Save "{}"': 'Lưu "{}"',
    "Remove": "Xóa",
    "Ask something first, then save it here": "Hãy hỏi AI trước, rồi lưu ở đây",
    "Saved": "Đã lưu",
    "The AI is still busy": "AI đang bận làm việc khác",
    "Send Files to iPhone...": "Gửi tệp sang iPhone...",
    "Get Files from iPhone...": "Lấy tệp từ iPhone...",
    "Control iPhone from Another Device...": "Điều khiển iPhone từ thiết bị khác...",
    "Control This PC from Another Device...": "Điều khiển PC này từ thiết bị khác...",
    "Connect to My iPhone by Itself": "Tự kết nối với iPhone của tôi",
    "Stop Control When the iPhone's Camera Opens": "Mở Camera trên iPhone thì ngắt điều khiển",
    "The Camera was opened on the iPhone, so control is off. Ctrl+U: on again":
        "iPhone vừa mở Camera nên đã ngắt điều khiển. Ctrl+U: nối lại",
    "Show iPhone Notifications on This PC": "Hiện thông báo iPhone trên PC này",
    "Always on Top": "Luôn nổi trên cùng",
    "Sound": "Âm thanh",
    "Full Screen": "Toàn màn hình",
    "Size": "Kích thước",
    "Small": "Nhỏ",
    "Medium": "Vừa",
    "Large": "Lớn",
    "Stream Quality": "Chất lượng hình",
    "Show Stream Info": "Hiện thông số hình",
    "Opacity": "Độ trong suốt",
    "Keep PC Awake While Mirroring": "Không cho PC ngủ khi đang phản chiếu",
    "Start with Windows": "Mở cùng Windows",
    # new versions
    "Tell Me About New Versions": "Báo cho tôi khi có bản mới",
    "Check for Updates...": "Kiểm tra bản mới...",
    "Version": "Phiên bản",
    "Update to {}...": "Cập nhật lên {}...",
    "PocketPane {} is out": "Đã có PocketPane {}",
    "Click to see what is new and to update": "Bấm để xem có gì mới và cập nhật",
    "You have {}.": "Bạn đang dùng bản {}.",
    "You have the newest version, {}.": "Bạn đang dùng bản mới nhất, {}.",
    "Could not look for a new version.": "Không kiểm tra được bản mới.",
    "Update Now": "Cập nhật ngay",
    "Later": "Để sau",
    "Open Download Page": "Mở trang tải",
    "Downloading PocketPane {}. The app then closes and opens again.":
        "Đang tải PocketPane {}. Tải xong app sẽ tự đóng rồi mở lại.",
    "PocketPane {} is installed": "Đã cập nhật lên PocketPane {}",
    "The update did not work. The version that you had is still there.":
        "Chưa cập nhật được. Bản bạn đang dùng vẫn còn nguyên.",
    "Save Screenshot": "Lưu ảnh màn hình",
    "Copy Screenshot": "Chép ảnh màn hình",
    "Record Screen": "Quay màn hình",
    "Rename PC...": "Đổi tên PC...",
    "Visible in Screen Mirroring": "Hiện trong Phản chiếu màn hình",
    "Allowed iPhones": "iPhone được phép",
    "Only Allowed iPhones Can Connect": "Chỉ iPhone được phép mới kết nối được",
    "Remove {} ({})": "Xóa {} ({})",
    "Open Media Folder": "Mở thư mục ảnh và video",
    "Open Log": "Mở nhật ký",
    "Quit": "Thoát",
    "Show Window": "Hiện cửa sổ",
    "Hide Window": "Ẩn cửa sổ",
    "Copy Photos from iPhone (Cable)...": "Chép ảnh từ iPhone (qua cáp)...",
    "Settings...": "Cài đặt...",
    # copying photos
    "Copy Photos from iPhone": "Chép ảnh từ iPhone",
    "Not on this PC yet": "Chưa có trên PC này",
    "Last 7 days": "7 ngày qua",
    "Last 30 days": "30 ngày qua",
    "All": "Tất cả",
    "Copy": "Chép",
    "Photo": "Ảnh",
    "on this PC": "đã có trên PC",
    "{} chosen, {}. They are copied to {}": "Đã chọn {} mục, {}. Sẽ chép vào {}",
    "There are no photos on this iPhone.": "iPhone này không có ảnh nào.",
    "Everything is on this PC already.": "Mọi ảnh và video đã có trên PC này.",
    "Photos that are only in iCloud are not listed: open them on the iPhone first.":
        "Ảnh chỉ còn trên iCloud không hiện ở đây: hãy mở ảnh đó trên iPhone trước.",
    "Copying. Leave the cable in.": "Đang chép. Đừng rút cáp.",
    "There is not enough space on this PC.": "PC này không đủ chỗ trống.",
    "{} could not be read from the iPhone, the others are copied. Click Read Again.":
        "Có {} mục không đọc được từ iPhone, các mục còn lại đã chép xong. Hãy bấm Đọc lại.",
    "edited": "đã chỉnh sửa",
    "Could not open the folder": "Không mở được thư mục",
    "Could not save: {}": "Không lưu được: {}",
    "Photos copied": "Đã chép ảnh",
    "New on this PC: {}": "Mới trên PC này: {}",
    # settings
    "Settings": "Cài đặt",
    "This PC": "PC này",
    "Save to": "Lưu vào",
    "Pictures, Videos and Downloads": "Pictures, Videos và Downloads",
    "Change...": "Đổi...",
    "Default": "Mặc định",
    "Picture and Sound": "Hình và âm thanh",
    "Frame Rate": "Số hình mỗi giây",
    "Speaker": "Loa",
    "Same as Windows": "Theo Windows",
    "{} (not connected)": "{} (chưa kết nối)",
    "Window": "Cửa sổ",
    # setting up the control
    "Set Up iPhone Control": "Cài đặt điều khiển iPhone",
    "Controlling the iPhone with the mouse and keyboard needs a USB cable the first time. Up to iOS 26 it always needs "
    "the cable, and WebDriverAgent, a small helper app installed on the iPhone with your Apple ID. Work through the "
    "list; it re-checks by itself.":
        "Lần đầu điều khiển iPhone bằng chuột và bàn phím thì cần cáp USB. Từ iOS 26 trở xuống luôn cần cáp, và cần "
        "WebDriverAgent, một ứng dụng phụ nhỏ cài lên iPhone bằng Apple ID của bạn. Hãy làm lần lượt theo danh sách; "
        "cửa sổ này tự kiểm tra lại.",
    "PocketPane's iPhone tools": "Công cụ iPhone của PocketPane",
    "Apple USB driver (Apple Devices / iTunes)": "Driver USB của Apple (Apple Devices / iTunes)",
    "iPhone connected and trusted": "Đã cắm iPhone và đã tin cậy",
    "Developer Mode on the iPhone": "Chế độ nhà phát triển trên iPhone",
    "WebDriverAgent installed on the iPhone": "WebDriverAgent đã cài trên iPhone",
    "WebDriverAgent signature still valid": "Chữ ký WebDriverAgent còn hạn",
    "Start control": "Bật điều khiển",
    'Install "Apple Devices" from the Microsoft Store, or iTunes from apple.com if the Store says your Windows is too '
    'old ("Get iTunes"), open it once with the iPhone connected, then click Check again.':
        'Cài "Apple Devices" từ Microsoft Store, hoặc iTunes từ apple.com nếu Store báo Windows quá cũ ("Tải iTunes"), '
        'mở lên một lần khi đang cắm iPhone, rồi bấm Kiểm tra lại.',
    'Connect the iPhone with a USB cable, unlock it and tap "Trust" (then enter the passcode).':
        'Cắm iPhone bằng cáp USB, mở khóa rồi chạm "Tin cậy" (sau đó nhập mật mã).',
    'Click "Show Developer Mode", then on the iPhone: Settings > Privacy & Security > Developer Mode > On. The phone '
    'restarts; unlock it and tap Turn On.':
        'Bấm "Hiện Chế độ nhà phát triển", rồi trên iPhone: Cài đặt > Quyền riêng tư & Bảo mật > Chế độ nhà phát triển '
        '> Bật. Máy khởi động lại; hãy mở khóa và chạm Bật.',
    'Click "Download WebDriverAgent", then install the downloaded WebDriverAgentRunner.ipa with Sideloadly '
    '(sideloadly.io) using your Apple ID. A free Apple ID works for 7 days at a time.':
        'Bấm "Tải WebDriverAgent", rồi cài file WebDriverAgentRunner.ipa vừa tải bằng Sideloadly (sideloadly.io) với '
        'Apple ID của bạn. Apple ID miễn phí dùng được 7 ngày mỗi lần.',
    "Install WebDriverAgentRunner.ipa again with Sideloadly to renew it (free Apple ID: every 7 days).":
        "Cài lại WebDriverAgentRunner.ipa bằng Sideloadly để gia hạn (Apple ID miễn phí: 7 ngày một lần).",
    'Click "Turn on control". The first start also downloads the Developer Disk Image (needs Internet). If the iPhone '
    'says "Untrusted Developer": Settings > General > VPN & Device Management > your Apple ID > Trust, then try again.':
        'Bấm "Bật điều khiển". Lần đầu còn tải Developer Disk Image (cần Internet). Nếu iPhone báo "Nhà phát triển '
        'không đáng tin cậy": Cài đặt > Cài đặt chung > Quản lý VPN & Thiết bị > Apple ID của bạn > Tin cậy, rồi thử '
        'lại.',
    "WebDriverAgent is not installed.": "Chưa cài WebDriverAgent.",
    "Apple's USB service is not running.": "Dịch vụ USB của Apple chưa chạy.",
    "{}  (several iPhones connected: the first one is used)": "{}  (đang cắm nhiều iPhone: dùng máy đầu tiên)",
    "Not needed on iOS {}.": "Không cần trên iOS {}.",
    "Not needed: this iPhone is controlled directly.": "Không cần: iPhone này được điều khiển trực tiếp.",
    "Could not read the expiry date (it is checked when control starts).":
        "Không đọc được ngày hết hạn (sẽ kiểm tra khi bật điều khiển).",
    "Expired on {}.": "Đã hết hạn ngày {}.",
    "Valid until {} ({} days left).": "Còn hạn đến {} (còn {} ngày).",
    "Get Apple Devices": "Tải Apple Devices",
    "Get iTunes": "Tải iTunes",
    "Show Developer Mode": "Hiện Chế độ nhà phát triển",
    "Download WebDriverAgent": "Tải WebDriverAgent",
    "The download is not the file that PocketPane knows, so it was not used. Try again later.":
        "Tệp tải về không đúng bản mà PocketPane biết nên không được dùng. Hãy thử lại sau.",
    "Open Sideloadly": "Mở Sideloadly",
    "Turn on control": "Bật điều khiển",
    "Checking...": "Đang kiểm tra...",
    "Check again": "Kiểm tra lại",
    'Everything is set up. Click "Turn on control".': 'Đã sẵn sàng. Hãy bấm "Bật điều khiển".',
    "Next: {}.": "Bước tiếp theo: {}.",
    "Working...": "Đang làm...",
    "The Developer Mode switch is now visible. On the iPhone: Settings > Privacy & Security > Developer Mode > On, then "
    "Restart. After the restart unlock it and tap Turn On.":
        "Nút Chế độ nhà phát triển đã hiện. Trên iPhone: Cài đặt > Quyền riêng tư & Bảo mật > Chế độ nhà phát triển > "
        "Bật, rồi Khởi động lại. Sau đó mở khóa và chạm Bật.",
    "Could not show the Developer Mode switch": "Không hiện được nút Chế độ nhà phát triển",
    "Saved {}. Install it with Sideloadly using your Apple ID.":
        "Đã lưu {}. Hãy cài bằng Sideloadly với Apple ID của bạn.",
    "Failed: {}": "Bị lỗi: {}",
    # control from another device
    "Remote control": "Điều khiển từ xa",
    "Remote control ended": "Đã kết thúc điều khiển từ xa",
    "It is on already. End it first ({}).": "Đang bật rồi. Hãy kết thúc trước ({}).",
    "this PC": "PC này",
    "the iPhone": "iPhone",
    "Control {} from another device": "Điều khiển {} từ thiết bị khác",
    "From anywhere, over the Internet": "Từ bất cứ đâu, qua Internet",
    "On the same Wi-Fi (fastest; the browser warns once about the certificate)":
        "Cùng Wi-Fi (nhanh nhất; trình duyệt cảnh báo chứng chỉ một lần)",
    "I will not be at this PC: ask for a PIN instead of asking me":
        "Tôi không ngồi ở PC này: hỏi mã PIN thay vì hỏi tôi",
    "QR code of the address below": "Mã QR của địa chỉ bên dưới",
    "Start": "Bắt đầu",
    "End": "Kết thúc",
    "Refuse": "Từ chối",
    "Both devices have to be on the same network, and it should be one where you trust every device: another one there "
    "could pretend to be this PC. Elsewhere use the Internet.":
        "Hai thiết bị phải cùng mạng, và nên là mạng mà bạn tin mọi thiết bị: máy khác trong mạng có thể giả làm PC này. "
        "Ở nơi khác hãy dùng Internet.",
    "The way there is a free Cloudflare tunnel (trycloudflare.com), under Cloudflare's terms. Picture and input are "
    "encrypted from this PC to the browser; Cloudflare only delivers the page.":
        "Kết nối đi qua đường hầm miễn phí của Cloudflare (trycloudflare.com), theo điều khoản của Cloudflare. Hình và "
        "thao tác được mã hóa từ PC này đến trình duyệt; Cloudflare chỉ chuyển trang web.",
    "Start downloads Cloudflare's program once: cloudflared {}, {} MB, from github.com/cloudflare/cloudflared.":
        "Khi bấm Bắt đầu, chương trình của Cloudflare được tải về một lần: cloudflared {}, {} MB, từ "
        "github.com/cloudflare/cloudflared.",
    "This PC is not connected to a network.": "PC này chưa kết nối mạng.",
    "Turn on iPhone control first (Ctrl+U).": "Hãy bật điều khiển iPhone trước (Ctrl+U).",
    "Not while PocketPane runs as administrator: start it normally first.":
        "Không dùng được khi PocketPane chạy với quyền quản trị: hãy mở lại bình thường.",
    "Preparing...": "Đang chuẩn bị...",
    "The tunnel was lost.": "Đường hầm bị mất kết nối.",
    "It did not work: {}": "Không được: {}",
    "Scan this with the device that is to control {}.": "Quét mã này bằng thiết bị sẽ điều khiển {}.",
    "It works once, for 10 minutes.": "Mã dùng được một lần, trong 10 phút.",
    "The connected iPhone opens this by itself, there is nothing to scan (iOS keeps its camera black while PocketPane "
    "controls it).":
        "iPhone đang kết nối sẽ tự mở trang này, không cần quét (iOS tắt camera khi PocketPane đang điều khiển).",
    "Open this on ANOTHER device: a second phone, a tablet or a computer. Not on this iPhone: it is the one being "
    "controlled, and iOS keeps its camera black meanwhile.":
        "Hãy mở trên THIẾT BỊ KHÁC: điện thoại thứ hai, máy tính bảng hoặc máy tính. Không mở trên iPhone này: nó là máy "
        "đang được điều khiển, và iOS tắt camera trong lúc đó.",
    "PIN: {} - do not send it together with the link.": "PIN: {} - đừng gửi chung với đường link.",
    "You are asked here before anything is shown.": "PC này sẽ hỏi bạn trước khi cho xem bất cứ thứ gì.",
    "Closing this window ends it.": "Đóng cửa sổ này là kết thúc.",
    "A device ({}) wants to see and control {}.": "Một thiết bị ({}) muốn xem và điều khiển {}.",
    "Allow it only if it shows this number:": "Chỉ cho phép nếu thiết bị đó hiện đúng số này:",
    "{} is controlling {}": "{} đang điều khiển {}",
    "{} is controlling {}.": "{} đang điều khiển {}.",
    "{} is away and can come back to {} for 10 minutes": "{} tạm ngắt, có thể quay lại {} trong 10 phút",
    "It has ended, and this code does not work any more. Close this window and start again.":
        "Đã kết thúc, mã này không dùng được nữa. Hãy đóng cửa sổ này và bắt đầu lại.",
    "Nobody controls {} from outside any more.": "Không còn ai điều khiển {} từ bên ngoài.",
    # license
    "Enter your license key:": "Nhập mã bản quyền:",
    "That key is not valid or has expired.": "Mã này không đúng hoặc đã hết hạn.",
    # dialogs
    "New iPhone": "iPhone mới",
    '"{}" wants to show its screen on this PC.': '"{}" muốn chiếu màn hình lên PC này.',
    "Device ID: {}": "Mã thiết bị: {}",
    "If you allow it, choose this PC again in Screen Mirroring on the iPhone.":
        "Nếu cho phép, hãy chọn lại PC này trong Phản chiếu màn hình trên iPhone.",
    "Type this code on the iPhone:": "Nhập mã này trên iPhone:",
    "Allow": "Cho phép",
    "Don't Allow": "Không cho phép",
    "Cancel": "Hủy",
    "iPhone control": "Điều khiển iPhone",
    "Setup Guide": "Hướng dẫn cài đặt",
    "PC Name": "Tên PC",
    "Name of this PC in Screen Mirroring on the iPhone:": "Tên PC này trong Phản chiếu màn hình trên iPhone:",
    "Send Files to the iPhone": "Gửi tệp sang iPhone",
    "Files": "Tệp",
    "Scan with the iPhone's camera to get the files, or to send some to this PC.":
        "Quét bằng camera iPhone để nhận tệp, hoặc gửi tệp sang PC này.",
    "Opened on the iPhone, there is nothing to scan (iOS keeps its camera black while PocketPane controls it).":
        "Đã mở trên iPhone, không cần quét (iOS tắt camera khi PocketPane đang điều khiển).",
    "Both have to be on the same Wi-Fi. Closing this window ends it.":
        "Hai máy phải cùng Wi-Fi. Đóng cửa sổ này là kết thúc.",
    "Open on the iPhone": "Mở trên iPhone",
    "App name or web address": "Tên ứng dụng hoặc địa chỉ web",
    "Open {}": "Mở {}",
    "Loading the apps...": "Đang đọc danh sách ứng dụng...",
    "The iPhone did not answer. Try again.": "iPhone không trả lời. Hãy thử lại.",
    "Text on the iPhone's Screen": "Chữ trên màn hình iPhone",
    "Reading...": "Đang đọc...",
    "No text was found on this screen.": "Màn hình này không có chữ đọc được.",
    "Copy All": "Chép hết",
    "Read Again": "Đọc lại",
    # Ask AI
    'The AI wants to tap "{}" on the iPhone.\n\nAllow it?': 'AI muốn bấm "{}" trên iPhone.\n\nCho phép không?',
    "The AI wants to tap a place on the iPhone that has no name, so PocketPane cannot tell what it does.\n\nAllow it?":
        "AI muốn bấm vào một chỗ không có tên trên iPhone, nên PocketPane không biết nó làm gì.\n\nCho phép không?",
    "The AI wants to remember these steps, to do them again when you ask:\n\n{}\n{}\n\nSave them?":
        "AI muốn nhớ các bước này, để lần sau bạn nhờ là làm lại nhanh:\n\n{}\n{}\n\nLưu lại không?",
    'The AI wants to press Enter on the iPhone next to "{}", which may send the text.\n\nAllow it?':
        'AI muốn bấm Enter trên iPhone, cạnh nút "{}", có thể sẽ gửi chữ đi.\n\nCho phép không?',
    "The AI wants to open this link on the iPhone:\n{}\n\nAllow it?": "AI muốn mở link này trên iPhone:\n{}\n\nCho phép không?",
    "Ask AI...": "Nhờ AI...",
    "Ask AI": "Nhờ AI",
    "Thinking": "Đang nghĩ",
    "Working": "Đang làm",
    "Opening an app": "Đang mở ứng dụng",
    "Opening a link": "Đang mở link",
    "Typing": "Đang gõ",
    "Looking": "Đang xem",
    "Waiting": "Đang chờ",
    "Scrolling": "Đang cuộn",
    "Swiping": "Đang vuốt",
    "Looking for the app": "Đang tìm ứng dụng",
    "Tapping": "Đang chạm",
    "Holding": "Đang nhấn giữ",
    "Doing saved steps": "Đang làm các bước đã lưu",
    "Done.": "Xong.",
    "Stopped.": "Đã dừng.",
    "The AI could not finish this.": "AI chưa làm xong được việc này.",
    "Stopped after {} steps. Try a smaller request.": "Đã dừng sau {} bước. Hãy thử yêu cầu nhỏ hơn.",
    "The AI stopped unexpectedly. {}": "AI dừng đột ngột. {}",
    "Your Claude plan is used up for now. Stopped, so that no extra usage is billed.":
        "Gói Claude của bạn tạm hết hạn mức. Đã dừng để không bị tính thêm tiền.",
    "Claude is set up to bill the paid API on this PC, so it was not used. Sign in with your Claude plan instead: "
    "claude auth login":
        "Claude trên PC này đang dùng API trả tiền nên không được chạy. Hãy đăng nhập bằng gói Claude: claude auth login",
    "The settings of {} could not be read, so it was not started: {}":
        "Không đọc được cài đặt của {} nên không khởi động: {}",
    "{} is not signed in on this PC.": "{} chưa đăng nhập trên PC này.",
    "Sign in with your {} account in the window that opens, then ask again.":
        "Hãy đăng nhập tài khoản {} trong cửa sổ hiện ra, rồi hỏi lại.",
    "Sign In": "Đăng nhập",
    "{} needs {}, which is not installed on this PC.": "{} cần {}, PC này chưa cài.",
    "Install it from {}, sign in with your {} account, then ask again. Or choose another AI: right-click, Ask AI With.":
        "Hãy cài từ {}, đăng nhập tài khoản {} rồi hỏi lại. Hoặc chọn AI khác: chuột phải > Chọn AI.",
    "Let {} see and operate your iPhone?": "Cho {} xem và thao tác iPhone của bạn?",
    "While it works on a request, what is on the iPhone's screen is sent to {} under your own account and counts "
    "towards your plan. {}It is told to ask before it sends, buys or deletes anything, but it can make mistakes: "
    "watch it, and press the stop button if needed.":
        "Khi AI đang làm, nội dung màn hình iPhone được gửi cho {} bằng tài khoản của bạn và tính vào gói của bạn. "
        "{}AI được dặn phải hỏi trước khi gửi, mua hoặc xóa, nhưng vẫn có thể nhầm: hãy nhìn khi nó làm và bấm nút "
        "dừng nếu cần.",
    "Google may use it to improve its products, depending on your Antigravity settings. If you signed in to "
    "Antigravity with a Google Cloud project (Pay As You Go), Google bills that project instead. ":
        "Google có thể dùng nội dung này để cải thiện sản phẩm, tùy cài đặt Antigravity của bạn. Nếu bạn đăng nhập "
        "Antigravity bằng dự án Google Cloud (Pay As You Go), Google tính tiền dự án đó. ",
}
LANGUAGES = (("English", "en"), ("Tiếng Việt", "vi"))
PATTERNS = [(re.compile("(.*?)".join(map(re.escape, k.split("{}")))), v) for k, v in VI.items() if "{}" in k]
current = "en"


def use(code):
    """en or vi; anything else: Vietnamese where Windows shows dates and numbers the Vietnamese way."""
    global current
    if code not in ("en", "vi"):
        from PySide6.QtCore import QLocale

        code = "vi" if QLocale.system().language() == QLocale.Language.Vietnamese else "en"
    current = code


def t(text):
    if current != "vi" or not text:
        return text
    if text in VI:
        return VI[text]
    for mark in ("\n", "\t"):  # line by line; a menu entry and its keys
        if mark in text:
            return mark.join(map(t, text.split(mark)))
    for pattern, vi in PATTERNS:
        if m := pattern.fullmatch(text):
            return vi.format(*m.groups())
    return text

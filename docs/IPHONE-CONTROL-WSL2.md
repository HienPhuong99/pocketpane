# Điều khiển iPhone bằng AI (MCP) trên Windows — 2 phương án

Tài liệu này tổng hợp cả hai cách để AI (Antigravity, Claude Code, Codex...) tự động nhìn màn hình, đọc cây UI, chạm/vuốt/gõ chữ tiếng Việt và mở app trên iPhone thật — đặc biệt tối ưu cho **iOS 27+** (không cần cài WDA, không cần Apple ID, không cần Sideloadly).

---

## Tổng quan 2 phương án

| Tiêu chí | Phương án A: PocketPane Native MCP (Windows) | Phương án B: `Derrors/iphone-control` v0.5.1 (WSL2) |
|---|---|---|
| Nơi chạy | Trực tiếp trên Windows (`iphone_mirror.mcp_server`) | Trong WSL2 Ubuntu + `usbipd-win` |
| Cấu hình sẵn | **Đã đăng ký sẵn** vào `%USERPROFILE%\.gemini\config\mcp_config.json` dưới tên `iphone-control` | Cần bạn chạy script với quyền Admin 1 lần |
| Hỗ trợ iOS 27+ không cần WDA | **Có** (CoreDevice `UserspaceRsdTunnel`, `UniversalHIDService`, `IndigoHID`, `ScreenCaptureService`, `AppService`, `PasteboardService`, `AccessibilityAudit`) | **Có** (native Rust `remoteAXService` 64 luồng, `dtuhidd`, HEVC 60fps viewer, auto-unlock, Wi-Fi `wifi on`) |
| Hỗ trợ iOS 17–26 | Tự động fallback sang WDA | Tự động dùng WDA |
| Khi nào nên dùng | Muốn chạy ngay trên Windows, không cần WSL2 hay quyền Admin | Muốn thêm điều khiển **Wi-Fi không dây** (`wifi on`), web viewer 60fps hoặc cơ chế đọc cây 64 luồng của `Derrors/iphone-control` |

---

## Điều kiện tiên quyết về phần cứng (bắt buộc cho cả A và B)

Nếu Windows chạy `control.bat doctor` báo `[FAIL] No usable iPhone on USB` và không thấy thiết bị `VID_05AC`:
1. Kiểm tra lại **dây cáp**: nhiều cáp USB-C/Lightning chỉ hỗ trợ sạc, không có dây data (`D+/D-`). Hãy dùng cáp truyền dữ liệu (cáp zin Apple hoặc cáp data chuẩn).
2. Cắm vào cổng USB sau mainboard (tránh hub chia cổng).
3. Mở khóa màn hình iPhone → bấm **Tin cậy (Trust)** → nhập mật mã máy.
4. Trên iPhone (iOS 16+): bật **Cài đặt → Quyền riêng tư & Bảo mật → Chế độ nhà phát triển (Developer Mode)** (chạy `control.bat reveal-dev-mode` nếu chưa hiện).

---

## Phương án A: PocketPane Native MCP (đã cài sẵn)

Server MCP chạy bằng lệnh [mcp.bat](../mcp.bat) (hoặc `python -m iphone_mirror.mcp_server`) và đã được khai báo sẵn trong `%USERPROFILE%\.gemini\config\mcp_config.json`.

### 20 MCP tools có sẵn cho AI

- **Quan sát:** `iphone_status`, `iphone_doctor`, `iphone_screenshot` (scale theo point, có hỗ trợ crop/zoom vùng `x, y, width, height`), `iphone_list_elements`, `iphone_wait_for`, `iphone_list_apps`
- **Thao tác:** `iphone_tap`, `iphone_tap_element` (tự cuộn tìm phần tử), `iphone_swipe`, `iphone_long_press`, `iphone_type_text` (dán UTF-8 tiếng Việt qua Pasteboard + Cmd+V), `iphone_press_button` (`home`, `lock`, `volume_up`, `volume_down`, `mute`, `siri`)
- **Ứng dụng & Luồng:** `iphone_launch_app`, `iphone_terminate_app`, `iphone_open_url`, `iphone_batch` (tối đa 30 bước/lần gọi), `iphone_routine` (lưu và làm lại các bước), `iphone_scroll_collect`
- **Thiết bị:** `iphone_list_devices`, `iphone_select_device`

Mọi tool thao tác đều hỗ trợ tham số `then: "elements" | "screenshot"` để trả về trạng thái màn hình ngay sau khi thao tác ổn định.

---

## Phương án B: Cài `Derrors/iphone-control` v0.5.1 qua WSL2 + `usbipd-win`

Dùng script [tools/setup_wsl_iphone_control.ps1](../tools/setup_wsl_iphone_control.ps1):

1. **Mở PowerShell với quyền Administrator** và cài WSL2 + `usbipd-win`:
   ```powershell
   cd <thư-mục-pocketpane>
   powershell -ExecutionPolicy Bypass -File tools\setup_wsl_iphone_control.ps1 -InstallPrereqs
   ```
   *(Nếu máy mới bật WSL lần đầu, hãy khởi động lại Windows và mở app Ubuntu 1 lần để tạo user Linux.)*

2. **Cài `usbmuxd` và `Derrors/iphone-control` vào Ubuntu WSL2:**
   ```powershell
   powershell -ExecutionPolicy Bypass -File tools\setup_wsl_iphone_control.ps1 -InstallInWsl
   ```

3. **Gắn USB iPhone vào WSL2 (PowerShell Administrator):**
   ```powershell
   usbipd list
   # Tìm dòng Apple iPhone (ví dụ BUSID = 1-2) rồi chạy:
   powershell -ExecutionPolicy Bypass -File tools\setup_wsl_iphone_control.ps1 -AttachBusId 1-2
   ```

4. **Khởi động `usbmuxd` & ghép đôi lần đầu trong WSL2:**
   ```bash
   sudo service usbmuxd start
   iphone-control
   iphone-control doctor
   # Tùy chọn bật điều khiển không dây qua Wi-Fi rồi rút cáp:
   iphone-control wifi on
   ```

5. **Kết nối MCP từ WSL2 sang Antigravity (nếu muốn chuyển sang bản WSL2):**
   Chạy `powershell -ExecutionPolicy Bypass -File tools\setup_wsl_iphone_control.ps1 -PrintMcpConfig` để lấy cấu hình `"iphone-control-wsl"` dán vào `mcp_config.json`.

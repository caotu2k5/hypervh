# HyperVH — Việt Hóa HyperOS Không Cần Root / Không Cần Unlock Bootloader

## 1. Cách chọn file `.mtz` phù hợp

| File | Đối tượng khuyên dùng | Đặc điểm |
| :--- | :--- | :--- |
| **`Tiếng Việt Gộp Nhanh - Fix Lag & Máy Gập Pad.mtz`** | **Khuyên dùng** cho điện thoại, **máy gập (MIX Fold / MIX Flip)**, **Xiaomi Pad** & máy muốn mở app nhanh, không lag | Gộp Giao diện (`com.android.systemui` kèm lịch Âm) + 33 ứng dụng hệ thống vào 1 file (~3.3 MB). Đã loại bỏ các gói global gây nghẽn `AssetManager` / văng Home và bổ sung đủ `wallpaper/` + `preview/` chuẩn cho `MIUIThemeManagerHD` & `HyperTheme`. |
| `Tiếng Việt giao diện - OS3.mtz` + `Tiếng Việt ứng dụng hệ thống - OS 3.mtz` | Người dùng muốn giữ nguyên bản gốc tách rời (~5.5 MB + ~7.2 MB) | Phiên bản full tiếng Việt kèm thêm `framework-res`, `framework-miui-res`, `com.miui.core` và icon pin/drawable tuỳ chỉnh (Việt hoá thêm một số hộp thoại dùng chung, nhưng mở app có thể bị chậm hơn). |
| `Roboto-Fallback-VF.mtz` | Tuỳ chọn cho mọi thiết bị | Font hỗ trợ hiển thị tiếng Việt đầy đủ. |

---

## 2. Hướng dẫn cài đặt nhanh (Không cần Unlock Bootloader / Không cần Shizuku)

> Các bạn có thể không cần cài Shizuku, chỉ cài `HyperTheme`.
>
> Cài thêm app **Zyper** và chạy trước, bật Zyper lên, bật **Autostart (Tự khởi chạy)** và đặt **Pin: Không hạn chế (No restrictions)** để không bị reset theme: https://play.google.com/store/apps/details?id=com.htetz.zyper

1. Cài **`HyperTheme_1.1.17(38)_Viet.apk`** và **Zyper** (bật Autostart + Pin Không hạn chế).
2. Mở **HyperTheme**, chọn **Import `.mtz`** và trỏ tới **`Tiếng Việt Gộp Nhanh - Fix Lag & Máy Gập Pad.mtz`** (hoặc cặp file gốc nếu muốn).
3. Mở app **Chủ đề (Themes)** hệ thống -> **Tôi (My Account)** -> **Chủ đề (Themes)** -> chọn theme vừa nhập và bấm **Áp dụng (Apply)**.
4. *(Lưu ý cho máy gập Fold/Flip và Xiaomi Pad dùng `MIUIThemeManagerHD`:* bản gộp giữ nguyên chuẩn Light Mode + Dark Mode; nếu muốn giữ hình nền cũ của máy, chỉ cần đổi lại hình nền trong app Chủ đề hoặc bỏ tick **Màn hình khoá / Hình nền** khi áp dụng nếu thiết bị hỗ trợ).

---

## 3. Nguyên nhân kỹ thuật & Benchmark thực tế

Đo kiểm thực tế trên **Xiaomi MIX Fold 4** (`24072PX77C` / `goku`, ROM China **HyperOS 2.0 `OS2.0.211.0.VNVCNXM`**, Android 15, Bootloader Locked):

### Vì sao mở app bị chậm / lỗi Home `"System init failed, auto restored"`?
Nguyên nhân **không phải** do dung lượng `.mtz` lớn, mà do cơ chế nạp theme trong `MiuiResources`:
1. **Tranh chấp khoá `AssetManager` toàn hệ thống:** Khi `.mtz` chứa các gói global (`framework-res`, `framework-miui-res`, `com.miui.core`, `com.milink.service`, `com.miui.personalassistant`), hàm `ThemeResourcesPackage.getTopLevelThemeResources()` nạp chúng vào **mọi tiến trình ứng dụng** lúc khởi động, gọi hàng nghìn lần `AssetManager.getResourceIdentifier()` tranh chấp cùng một monitor lock `synchronized (AssetManager)`. Khi về màn hình chính (`com.miui.home`) và tải ~80 icon app cùng lúc, luồng UI bị treo **`16,509 ms`** (vượt ngưỡng ANR nên hệ thống báo `"System init failed, auto restored"`).
2. **Khoá XML thừa không khớp `resources.arsc`:** Các `<string>` không tồn tại trong APK của phiên bản ROM đang chạy (hoặc tag `<bool>` / `<array>` / `res/` drawable không tương thích) khiến `ThemeValues.getIdentifierWithFallback()` gọi JNI tra cứu lại 3–5 lần cho mỗi khoá thừa.

**Kết quả sau khi loại bỏ gói global & chuẩn hoá XML:**
- Thời gian nạp Home (`com.miui.home`) giảm từ **`16,509 ms` (ANR)** xuống còn **`625 ms`** (nhanh hơn **~26,4 lần**), mở Settings và các app hệ thống tức thì, không còn cảnh báo auto-restore.

### Vì sao Xiaomi Fold & Xiaomi Pad không hiện hoặc không áp dụng được theme?
App Chủ đề bản tablet/máy gập (**`MIUIThemeManagerHD`** `v8.9.3.0`) và bộ import của `HyperTheme` kiểm tra sự tồn tại của bộ hình nền và ảnh preview chuẩn bên trong file `.mtz`:
- Cần có `wallpaper/default_wallpaper.jpg` và `wallpaper/default_lock_wallpaper.jpg` khác rỗng (các file `.mtz` trước đó có thư mục `wallpaper/` trống 0 byte).
- Cần có đầy đủ `preview/preview_cover_0.jpg`, `preview/preview_launcher_0.jpg`, `preview/preview_lockscreen_0.jpg` (bản gốc đặt tên là `preview_*_mask_*.png` thực chất là JPEG `1220x2712` nặng ~5.33 MB không khớp tên chuẩn).

---

## 4. Công cụ tối ưu `.mtz` (`tools/optimize_mtz.py`)

Script Python thuần (không bắt buộc cài thêm thư viện ngoài; tự động dùng Pillow để nén gọn ảnh preview nếu có sẵn) giúp gộp và tối ưu bất kỳ file `.mtz` nào cho các bản cập nhật sau:

### Cách chạy cơ bản (tạo bản gộp dùng chung cho OS2/OS3, Fold & Pad)
```bash
python tools/optimize_mtz.py \
  --inputs "Tiếng Việt giao diện - OS3.mtz" "Tiếng Việt ứng dụng hệ thống - OS 3.mtz" \
  --output "Tiếng Việt Gộp Nhanh - Fix Lag & Máy Gập Pad.mtz" \
  --title "Tiếng Việt Gộp Nhanh (OS2/OS3)" \
  --author "Hyper 14 / caotu2k5" \
  --version "3.2"
```

### Lọc sạch 100% khoá `<string>` thừa theo đúng `resources.arsc` của máy qua ADB
Nếu muốn tối ưu tối đa tốc độ mở app cho riêng một phiên bản ROM cụ thể:
```bash
# Tự động pull APK từ máy qua ADB, trích xuất resources.arsc vào thư mục cache và lọc khoá thừa
python tools/optimize_mtz.py \
  --inputs "Tiếng Việt giao diện - OS3.mtz" "Tiếng Việt ứng dụng hệ thống - OS 3.mtz" \
  --output "TiengViet_ARSC_Pruned.mtz" \
  --adb-pull-arsc ./arsc_cache
```
Hoặc dùng lại thư mục đã có sẵn `<package>.arsc` / `<package>.apk` bằng cờ `--arsc-dir ./arsc_cache`. Xem thêm tuỳ chọn với `python tools/optimize_mtz.py --help`.

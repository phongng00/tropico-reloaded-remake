# Hướng dẫn tự viết Asset Browser cho Tropico (2001) trong Unity

Tài liệu này được tổng hợp từ dự án Godot `D:\GODOTPRJ\tropico-remake` (`scripts/formats/pk2_archive.gd`, `scripts/formats/imb_parser.gd`, `scenes/tools/asset_browser.gd`, `docs/formats/imb-pal-notes.md`).
Mục tiêu: bạn tự code lại từng lớp bằng C#. Mỗi bước có đặc tả, khung code và cách kiểm tra.

> Chỉ đọc file từ bản Tropico bạn sở hữu. Không commit asset gốc hay PNG đã xuất. Xem phần "Legal disclosure" trong README.

## 0. Kiến trúc

```
Pk2Archive  ->  đọc byte file theo tên (px.PK2..px4.PK2)
PalParser   ->  .PAL  -> bảng 256 màu RGBA
ImbParser   ->  .IMB + .PAL -> danh sách ImbLevel (Texture2D)
AssetBrowserWindow (EditorWindow) -> list + search + preview
```

Đặt code parser trong `Assets/Scripts/Formats/` (không phụ thuộc UnityEngine ngoài bước tạo Texture2D, để dễ test). Asset browser là `EditorWindow` đặt trong `Assets/Editor/`.

Cấu hình đường dẫn: lưu bằng `EditorPrefs` (ví dụ key `Tropico.GameDir`), trỏ tới thư mục chứa `px*.PK2`. Đừng copy dữ liệu vào `Assets/`.

## 1. Pk2Archive

**Định dạng (little-endian):**

| Offset | Kích thước | Ý nghĩa |
|---|---|---|
| 0 | u32 | chưa dùng |
| 4 | u32 | `count` số mục |
| 8 | `count * 13` | bảng thư mục |
| 8 + count*13 | ... | vùng dữ liệu |

Mỗi mục 13 byte: `u32 hash`, `u32 size`, `u32 relOffset`, 1 byte còn lại (chưa dùng). Offset thật = `8 + count*13 + relOffset`.

Pack nạp theo thứ tự `px.PK2, px2.PK2, px3.PK2, px4.PK2`. Nếu hash đã có thì giữ mục nạp trước.

**Hash tên file** (chuỗi chuyển sang CHỮ HOA ASCII):

```csharp
public static uint HashName(string name)
{
    uint h = 7;
    foreach (char c in name.ToUpperInvariant())
        h = unchecked((uint)c + h * 0x41C64E6Eu + 0x3039u);
    return h;
}
```

`uint` trong C# tự tràn 32-bit nên không cần mask. Nhớ dùng `unchecked`.

**Khung lớp:**

```csharp
public class Pk2Archive : IDisposable
{
    struct Entry { public string Pack; public uint Size; public long Offset; }
    readonly Dictionary<uint, Entry> _entries = new();

    public int OpenDir(string dir) { /* TODO: sắp xếp pack, gọi OpenPack */ }
    bool OpenPack(string path)     { /* TODO: BinaryReader, đọc header + bảng */ }
    public bool Has(string name)   => _entries.ContainsKey(HashName(name));
    public byte[] Read(string name){ /* TODO: FileStream.Seek + Read, mở theo yêu cầu */ }
}
```

**Kiểm tra:**
- Tổng số mục duy nhất khi mở 4 pack là **5.460**.
- `Has("Tropico.lng")` hoặc một tên `.imb` bạn biết phải trả về true.
- Chỉ giữ bảng thư mục trong RAM, không đọc cả pack.

Gợi ý: nếu thiếu mục, kiểm tra lại `unchecked` và thứ tự byte (`BinaryReader.ReadUInt32` đã là little-endian).

## 2. Đọc .PAL

Tên file palette là `%08x.pal` (hex 8 chữ số thường), ví dụ `6265fc08.pal`.

```
+0x00 u32 version = 104
+0x27 u32 count        (số bảng màu con; kích thước file = 0x121 + count*512)
+0x2B 246 byte bảng tra (+0x1D, tức file offset 0x48 = chỉ số bảng màu ban ngày)
+0x121 count * 512 byte: mỗi bảng 256 mục u16 RGB555 (little-endian)
```

Đổi RGB555 sang RGBA32:

```csharp
// v = u16
int r = (v >> 10) & 31, g = (v >> 5) & 31, b = v & 31;
r = (r << 3) | (r >> 2); // lặp cho g, b
```

(Nếu màu sai, thử đổi thứ tự R/B. Đây là bước tự kiểm tra bằng mắt.)

Chỉ số 0 trong sprite = trong suốt, nên đặt alpha 0 cho index 0 khi dựng pixel.

Bảng màu mặc định: `sub = file[0x48]` ban ngày. Bạn có thể cho người dùng đổi sub-palette để xem đêm/tint.

## 3. Đọc .IMB

Phần khó nhất. Làm theo từng bước và in log kiểm tra từng bước.

### 3.1 Header file (63 byte)

```
+0x00 u16 magic = 0x27D8
+0x02 u16 n_images   (1 = công trình, 8 = unit 8 hướng, 9/18 = địa hình, 224 = font/icon)
+0x04 u8 zmin, +0x05 u8 zmax, +0x06 u8 split
(phần còn lại: s_hi[7], base_end, s_lo[6])
```

Bước 1: chỉ cần kiểm tra magic và đọc `n_images`.

### 3.2 Header ảnh (26 byte mỗi ảnh, +2*n_frames nếu n_frames >= 2)

```
+0x00 u32 palette_id  (0 = không có .pal)
+0x04 u8[7] zmap
+0x0B u8[7] zshift
+0x12 u8 n_mips
+0x13 u32 n_frames
+0x17 u8 fmt   (2 = 8-bit thô, 3 = RLE)
```

Palette: tên file là `palette_id.ToString("x8") + ".pal"`.

### 3.3 Khối mip (zoom z = 6 xuống 0)

Mip chỉ "active" cho một ảnh khi `zshift[z] == 0` và (`z == 6` hoặc `zmap[z] != zmap[z+1]` hoặc `zshift[z+1] != 0`).

- **Pass 0** (mỗi ảnh active): header 7 byte (`hdr[5]` = số bảng, `hdr[6]` = số sub-record) + 2 u32 kích thước (+ `hdr[5]*4` byte nếu `hdr[5] >= 2`).
- **Pass 1** (mỗi ảnh active, `hdr[6]` sub-record): `[u32 len][i16 ax, ay][u16 w, h][payload]`.

Sub-record:
- `fmt == 2`: payload = 1 byte tag (`0x02`/`0x03`) + `w*h` byte index (0 = trong suốt).
- `fmt == 3`: payload = `len` byte, kết thúc bằng `0xC0` (tổng `len + 1` byte).
- `n_frames == 1` và `hdr[6] > 1`: các lớp (kể cả bóng) cùng một sprite, ghép theo `(ax, ay)`.
- `n_frames >= 2`: mỗi sub-record là một khung hoạt ảnh (khung 0 có thể là 1x1 giả).

Lộ trình khuyên dùng: làm trước `fmt == 2` (đơn giản), kiểm tra hình, sau đó mới làm RLE.

### 3.4 Luồng lệnh RLE (`fmt == 3`)

Bắt đầu bằng 1 byte tag (`0x02`), rồi offset dịch dòng đầu (1 byte nếu < 0x80, ngược lại 2 byte). Sau đó là các lệnh:

```
0x00        hết dòng, theo sau offset dịch dòng mới (1 hoặc 2 byte như trên)
0x01-0x7F   N pixel literal: màu = palette[byte]   (N byte theo sau)
0x80-0x9F   count = (b & 7), 0 = đọc byte kế: remap bóng/tint
0xA0-0xAF   count = (b & 0xF), 0 = đọc byte kế: pixel literal đục
0xB0-0xBF   count = (b & 0xF), 0 = đọc byte kế: literal có alpha, mỗi pixel 2 byte (màu, alpha)
0xC0        hết sub-record
0xC1-0xFF   bỏ qua (b & 0x3F) pixel trong suốt
```

Gợi ý: phần mô tả này là bản tóm tắt reverse engineering, có thể còn chi tiết chưa chính xác (ví dụ lệnh 0x80-0x9F và 0x01-0x7F). Hãy làm trước các lệnh chắc chắn (literal, skip, end) và so sánh ảnh với Godot asset browser. Nếu chưa đúng, đối chiếu với `imb_parser.gd` trong dự án Godot.

### 3.5 Tạo Texture2D

```csharp
var tex = new Texture2D(w, h, TextureFormat.RGBA32, false);
tex.SetPixels32(pixels);   // Color32[] theo hàng, lật trục Y vì Unity gốc ở dưới trái
tex.filterMode = FilterMode.Point;
tex.Apply();
```

Với công trình nhiều lớp: tạo canvas bao quanh các sub-record, vẽ từng lớp tại `(ax, ay)`.

Đừng quên `DestroyImmediate` texture cũ khi đổi mục để tránh rò rỉ trong Editor.

## 4. Asset Browser (EditorWindow)

Giao diện của bản Godot: danh sách bên trái (có ô tìm kiếm), bên phải xem trước + chọn cam view/hướng/zoom.

Bản Unity tối thiểu:

```csharp
public class TropicoAssetBrowser : EditorWindow
{
    [MenuItem("Tropico/Asset Browser")]
    static void Open() => GetWindow<TropicoAssetBrowser>("Tropico Assets");

    string _gameDir, _search;
    Pk2Archive _pk2;
    List<string> _names = new();
    Vector2 _scroll;
    Texture2D _preview;

    void OnEnable() { _gameDir = EditorPrefs.GetString("Tropico.GameDir", ""); }

    void OnGUI()
    {
        // 1. Ô chọn thư mục (EditorUtility.OpenFolderPanel) + nút "Load"
        // 2. Ô tìm kiếm (EditorGUILayout.TextField)
        // 3. ScrollView + nút cho từng mục (lọc theo _search)
        // 4. Khi chọn -> ImbParser -> _preview; vẽ bằng GUI.DrawTexture
    }
}
```

Đề xuất làm theo thứ tự:
1. Cửa sổ chọn thư mục và in số mục PK2 (kiểm tra 5.460).
2. Danh sách tên `.imb`. Lưu ý PK2 chỉ lưu hash, không có tên gốc, nên bạn cần nguồn tên: lấy từ `bldgtype.dat` + id công trình (quy ước `<id>bl1..bl4`) hoặc từ danh sách tên bạn tự lập. Xem `BldgTypeDb.resolve_imb_name` trong dự án Godot.
3. Xem trước ảnh một mục cố định để kiểm chứng parser.
4. Thêm tìm kiếm, chọn cam view, zoom.
5. Thêm đọc `bldgtype.dat` và `Tropico.lng` để hiện tên, kích thước, giá (làm sau cùng).

## 5. Checklist xác minh

- [ ] Hash trùng: mở 4 pack ra đúng 5.460 mục duy nhất.
- [ ] Magic `0x27D8` đúng cho mọi `.imb` đọc được.
- [ ] Ảnh `fmt == 2` hiển thị đúng màu.
- [ ] Ảnh `fmt == 3` không bị lệch dòng.
- [ ] Màu đúng với bản Godot (so sánh cạnh nhau).
- [ ] Không có file asset gốc nằm trong `Assets/` hay trong git (`git status`).

## 6. Chi tiết bổ sung cần tra trong dự án Godot khi tới bước đó

- Unit 8 hướng: `parse_directional_action` (cách ghép slice chẵn/lẻ và khung gốc).
- Zoom/mip chọn theo `only_zoom`.
- Dòng lệnh remap bóng `0x80-0x9F`.

## 7. Công cụ xuất asset (Python)

Xem [tools/export_tropico_assets.py](../tools/export_tropico_assets.py). Chỉ dùng thư viện chuẩn của Python 3.8+:

```powershell
python tools/export_tropico_assets.py "<thư mục cài Tropico>" TropicoGameData/export
```

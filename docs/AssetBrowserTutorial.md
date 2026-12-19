# Tutorial: Asset Browser (nhà 4 góc + zoom, dân đi bộ, công nhân làm việc)

Bài này nối tiếp [AssetBrowserGuide.md](AssetBrowserGuide.md). Cách làm dễ nhất: **không port parser sang C#**.
Dùng script Python để xuất PNG + `manifest.json`, rồi `EditorWindow` chỉ đọc PNG và phát animation.

## 0. Xuất dữ liệu

```powershell
python tools/export_tropico_assets.py "<thư mục cài Tropico>" TropicoGameData/export --all-units
```

`--all-units` là bắt buộc để có đủ khung hoạt ảnh. Không thêm `--best-zoom-only` nếu bạn muốn chọn zoom.
(Thử nhanh: thêm `--limit 300`, nhưng nhớ dữ liệu sẽ thiếu.)

Quy ước tên file (trong `TropicoGameData/export/`):

| Loại | Mẫu tên | Ví dụ |
|---|---|---|
| Nhà | `buildings/bl<góc 1-4><id><E/N/S/W>[_I<phần>]_L<zoom>.png` | `bl1cabaE_L0.png` |
| Unit | `units/<prefix><hành động><biến thể>_D<hướng 0-7>_F<khung>_L<zoom>.png` | `farwlk1_D3_F05_L0.png` |

- `bl1..bl4` là **4 góc nhìn camera** (xoay 90°). `E/N/S/W` là hướng đặt nhà. Một số nhà có nhiều phần `_I0`, `_I1`.
- `L0` là ảnh to nhất, mỗi mức tăng là nhỏ đi một nửa. Mức có sẵn khác nhau theo từng bank.
- Unit có **8 hướng** (`D0..D7`), không phải 4. Bản gốc chỉ vẽ 8 hướng; muốn "4 hướng" thì lấy `D0, D2, D4, D6` (cách một hướng).
- Hành động: `wlk` đi, `run` chạy, `car` mang hàng, `fid` đứng yên, `wrk` làm việc (có thể thêm `wk2`, `wk3`), `die` chết.
  Biến thể là số cuối (0-3), thường dùng `1`.

`manifest.json` là mảng, mỗi phần tử:
`{ file, w, h, anchor_x, anchor_y, bank, image, frame, zoom }`.
`image` là hướng (unit) hoặc phần (nhà). `anchor_x/y` là vị trí góc trên trái của ảnh so với điểm neo (chân unit / gốc nhà).

## 1. Dựng chỉ mục (Editor script)

Thêm package `com.unity.nuget.newtonsoft-json` (JsonUtility không đọc được mảng gốc).

```csharp
// Assets/Editor/TropicoIndex.cs
public class Entry { public string file, bank; public int w, h, anchor_x, anchor_y, image, frame, zoom; }

public class TropicoIndex
{
    public string Root;
    public List<Entry> All;

    public static TropicoIndex Load(string root)
    {
        var json = File.ReadAllText(Path.Combine(root, "manifest.json"));
        return new TropicoIndex { Root = root, All = JsonConvert.DeserializeObject<List<Entry>>(json) };
    }

    // tất cả entry của 1 bank, nhóm theo (image, zoom) -> danh sách khung theo thứ tự
    public ILookup<(int image, int zoom), Entry> ByBank(string bank) =>
        All.Where(e => e.bank == bank).OrderBy(e => e.frame).ToLookup(e => (e.image, e.zoom));

    public IEnumerable<string> Banks(string prefix) =>
        All.Select(e => e.bank).Where(b => b.StartsWith(prefix)).Distinct().OrderBy(b => b);
}
```

Đường dẫn gốc: `EditorPrefs` + `EditorUtility.OpenFolderPanel`, mặc định `<project>/TropicoGameData/export`.

Nạp ảnh (cache theo `file`):

```csharp
Texture2D LoadTex(string rel)
{
    if (_cache.TryGetValue(rel, out var t)) return t;
    t = new Texture2D(2, 2, TextureFormat.RGBA32, false) { filterMode = FilterMode.Point };
    t.LoadImage(File.ReadAllBytes(Path.Combine(Root, rel)));
    return _cache[rel] = t;
}
```

## 2. Tab "Nhà": 4 góc + zoom

Dữ liệu cần: danh sách nhà. Cách đơn giản: nhóm bank `bl[1-4]...` bằng regex `^bl([1-4])(.+?)([ENSW])?$` → (góc, id, hướng).

UI gợi ý:
1. Ô tìm kiếm + danh sách id nhà (`ScrollView`).
2. 4 nút / toolbar chọn góc `1..4`: `GUILayout.Toolbar(cam, new[]{"1","2","3","4"})`.
3. Toolbar chọn hướng `E N S W` (chỉ hiện hướng có bank).
4. Slider zoom: giá trị hợp lệ là các `zoom` có trong manifest của bank đó.
5. Nếu có nhiều phần `image`, vẽ chồng theo `anchor` (xem mục 5).

Tên bank = `$"bl{cam}{id}{facing}"`. Nếu không thấy, thử bỏ hậu tố hướng (một số nhà không có `E/N/S/W`).

Kiểm tra: bấm đổi góc 1→4 thì nhà phải xoay đúng 90° mỗi lần.

## 3. Tab "Dân đi bộ"

1. Chọn prefix unit (3 ký tự, ví dụ `far` nông dân, `ban` chủ ngân hàng). Danh sách prefix: lấy từ bank có `wlk` trong manifest (`Banks("").Where(b => b.Contains("wlk"))`).
2. Chọn hướng: toolbar 4 hướng (`D0 D2 D4 D6`) hoặc 8 hướng.
3. Phát animation: các khung của `(bank, image=D, zoom)` theo `frame` tăng dần.

```csharp
double _last; int _frame; Entry[] _frames;

void OnEnable()  { EditorApplication.update += Tick; }
void OnDisable() { EditorApplication.update -= Tick; }

void Tick()
{
    if (_frames == null || _frames.Length == 0) return;
    if (EditorApplication.timeSinceStartup - _last < 0.1008) return; // 0.1008s / khung, theo game gốc
    _last = EditorApplication.timeSinceStartup;
    _frame = (_frame + 1) % _frames.Length;
    Repaint();
}
```

Vẽ: `GUI.DrawTexture(rect, tex, ScaleMode.ScaleToFit)`, nhưng để animation không bị giật cần dùng **anchor** (mục 5), nếu không nhân vật sẽ "nhảy" vì mỗi khung có kích thước khác nhau.

Lưu ý: hướng `D0..D7` của các biến thể `0, 2, 3` có thể thứ tự khác biến thể 1. Hãy dùng biến thể 1 trước.

## 4. Tab "Công nhân làm việc ngoài trời"

Làm việc ngoài nhà = bank hành động `wrk` (và `wk2`, `wk3`) của unit, ví dụ `farwrk1` (nông dân), `cowwrk1`, `ec1wrk1`.

1. Liệt kê: `Banks("").Where(b => b.Contains("wrk") || b.Contains("wk2") || b.Contains("wk3"))`.
2. Giống tab đi bộ, nhưng đổi hành động. Thêm toolbar chọn `wrk / wk2 / wk3`.
3. Để gắn công nhân với nhà: trong `bldgtype.dat`, mỗi nhà có loại công nhân (`worker_unit_type`), và `unittype.dat` cho biết prefix của loại đó
   (mỗi bản ghi 125 byte: tên 20B, prefix 4B, alt-prefix 4B, ...). Cách đọc xem `bldg_type_db.gd` và `unit_type_db.gd` trong dự án Godot.
   Bước này làm sau cùng; ban đầu chỉ cần duyệt bank `wrk` theo tên.
4. Mẹo: hiện nhà và công nhân cạnh nhau, công nhân đứng ở góc nhà, để bạn thấy đúng bối cảnh.

Nhịp phát: `0.1008s` mỗi khung cho animation làm việc cũng là một xấp xỉ tốt; thời gian thật mỗi lần làm việc phụ thuộc kỹ năng (xem F-014 ở dự án Godot).

## 5. Dùng anchor để vẽ đúng vị trí

Mọi ảnh có `anchor_x, anchor_y` = tọa độ góc trên trái của ảnh so với điểm neo (chân unit / gốc nhà).
Để vẽ vào ô `origin` (điểm neo trên màn hình):

```csharp
var rect = new Rect(origin.x + e.anchor_x * scale, origin.y + e.anchor_y * scale, e.w * scale, e.h * scale);
GUI.DrawTexture(rect, LoadTex(e.file));
```

- Unit: `origin` cố định giữa preview, mọi khung dùng cùng `origin`. Nhờ đó chân không bị rung.
- Nhà nhiều phần (`_I0`, `_I1`...): vẽ theo thứ tự `image`, cùng `origin`.
- `scale` = 1 cho pixel-perfect; dùng số nguyên (2, 3) để phóng to bằng `FilterMode.Point`.

## 6. Thứ tự làm đề xuất

1. Cửa sổ chọn thư mục + đọc `manifest.json`, in số entry.
2. Preview 1 ảnh (tab nhà, bank cố định) + anchor.
3. Toolbar góc 1-4, hướng E/N/S/W, slider zoom.
4. Tab dân: phát `wlk` 1 hướng, rồi 4 hoặc 8 hướng.
5. Thêm các hành động (`run`, `car`, `fid`).
6. Tab công nhân: `wrk/wk2/wk3`.
7. Tùy chọn: gắn công nhân với nhà qua `bldgtype.dat` + `unittype.dat`.

## 7. Lỗi thường gặp

- **Animation rung**: quên dùng anchor hoặc dùng `origin` khác nhau mỗi khung.
- **Màu/viền lạ**: không đặt `FilterMode.Point`, hoặc `Texture2D` bật mipmap.
- **Không thấy hướng/khung**: chưa xuất với `--all-units` (chỉ có `F00`, 8 hướng).
- **Một số bank không có zoom bạn chọn**: lấy danh sách zoom từ manifest, đừng giả định `0..3`.
- **Không có tên nhà/unit**: bank chưa có tên sẽ là `imb_<hash>`; thêm tên vào `--names` nếu bạn biết.
- **Texture rò rỉ** khi đổi mục: gọi `DestroyImmediate` trong `OnDisable` cho texture trong cache.

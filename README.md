# Trùm Cuối

Ứng dụng cửa sổ Windows độc lập dạng **1 file `.exe` duy nhất** (tên cũ: Tiện Ích Tổng Hợp; đóng app là mọi việc đang chạy cũng dừng; riêng bản sao lưu, driver hay phần mềm đang cài dở ở Bước 4 thì Windows làm nốt).

## Cách mở nhanh
- **[TrumCuoi.exe](https://github.com/windy-nguyen/trum-cuoi/releases/latest/download/TrumCuoi.exe)**: click đúp là chạy, không cần cài. Chỉ có riêng file này thì máy thiếu ffmpeg, bộ tải và bộ nghe lời nói; app báo rõ thiếu gì.
- **[TrumCuoi-Setup.exe](https://github.com/windy-nguyen/trum-cuoi/releases/latest/download/TrumCuoi-Setup.exe)** (nên dùng): bộ cài cho máy mới. Có sẵn mọi thứ (ffmpeg, yt-dlp, Node.js, Python kèm bộ nghe, bộ tách nền, giọng đọc), không hỏi quyền quản trị, cài vào `%LOCALAPPDATA%\Programs\TrumCuoi`. Gỡ trong **Cài đặt → Ứng dụng** của Windows; video và file đã làm vẫn còn.
  - Cài lại hay cài bản mới đè lên thì cài đặt và danh sách tải còn nguyên. Để bộ cài nằm cạnh `TrumCuoi.exe` đang dùng thì lần cài đầu nó lấy luôn cài đặt và danh sách tải của bản đó.
  - Lần đầu nghe lời nói hoặc tách nền, app tải mô hình về (43 MB đến 1,5 GB tùy mức), cần có mạng.

## Khi máy khác chặn app
App chưa có chữ ký số nên máy lạ có thể chặn, dù app không có virus:
- **Bảng xanh “Windows protected your PC”:** bấm **More info** (Thông tin thêm) → **Run anyway** (Vẫn chạy). Microsoft không nhận đơn xin gỡ bảng này.
- **Diệt virus báo nhầm:** mở **Windows Security → Virus & threat protection → Protection history**, chọn mục của Trùm Cuối → **Actions → Allow**, rồi cài lại.
- **Gửi Microsoft xét báo nhầm:** [trang gửi file](https://www.microsoft.com/en-us/wdsi/filesubmission), chọn *Software developer* → *Incorrectly detected as malware/malicious*. Trang chỉ nhận file tối đa 50 MB, và bản mới nào cũng phải gửi lại.
- **Chắc nhất:** mua chữ ký số rồi ký cả hai file `.exe`.

## Tự cập nhật
- App tự tìm bản mới lúc mở và cứ 6 giờ một lần, tải sẵn ở phía sau. Có bản mới thì nút **Cập nhật bản …** hiện ở góc trái dưới: bấm một cái, app đóng rồi mở lại bằng bản mới sau vài giây. Muốn tìm ngay: bấm dòng công cụ ở góc trái dưới → **Kiểm tra bản mới**.
- Đang làm dở việc thì app không cho đổi bản. Bản mới không chạy được thì app tự quay về bản cũ.
- Bản mới lấy từ hai chỗ: trang GitHub ghi ở `PUBLISHED` trong `core/__init__.py` (để trống thì không hỏi mạng), và thư mục `ban_moi` nằm cạnh app: bỏ `TrumCuoi.exe` mới hơn vào đó là app tự thấy.

## Ra bản mới
1. Tăng `VERSION` trong `core/__init__.py` (chỗ duy nhất ghi số phiên bản). Không tăng thì app không coi là bản mới.
2. Máy build cần Python 3.10, PyInstaller, ffmpeg, Node.js và `bin/yt-dlp.exe` (lấy ở [yt-dlp](https://github.com/yt-dlp/yt-dlp/releases/latest), không nằm trong mã nguồn). Chạy **`build_exe.bat`** (chừng 5 phút): ra `TrumCuoi.exe` và `TrumCuoi-Setup.exe`. App đang mở thì bản mới nằm trong `ban_moi` và app tự hiện nút Cập nhật.
3. Đăng lên GitHub thì máy của mọi người tự thấy bản mới: một Release có nhãn dạng `v4.2`, gồm hai file trên và `SHA2-256SUMS` (mã SHA-256, hai dấu cách, `TrumCuoi.exe`).

## Cách dùng chung
- **Trang chủ:** dán link thì app tải luôn. Thả hoặc chọn một file thì những bước làm được với file đó sáng lên, bấm vào là mở sẵn file. Góc phải dưới cho biết RAM và ổ C đang đầy tới đâu.
- **Kéo thả file ở bước nào cũng được:** bước đang mở nhận được thì mở luôn, không thì app về trang chủ và gợi ý bước hợp với file đó.
- **Hai kiểu giao diện:** **Dễ thương** (sáng) và **Ngầu** (tối), đổi ở góc trái dưới hoặc bấm vào chiếc hộp ở trang chủ. App nhớ kiểu đã chọn.
- Bước nào cũng đi một nhịp: chọn file → làm → nút chính nằm ở góc phải dưới. Chưa có file thì trang chỉ hiện chỗ chọn file.
- Việc ít khi đổi nằm trong nút **Tùy chọn**. Thư mục lưu nằm ở góc trái dưới, bấm vào tên thư mục để đổi.
- Số có màu ở thanh bên là việc còn đang chờ. Góc trái dưới cùng là các công cụ đi kèm (yt-dlp, ffmpeg…), bấm vào để xem và tìm bản mới; lúc app đang làm gì thì dòng đó cho biết. **Nhật ký** nằm ngay bên cạnh.
- Kết quả không ghi đè lên nhau: làm lần nữa thì ra thêm file `… (2).mp4`, `… (3).mp4`.
- App chỉ mở một cửa sổ. Bấm mở lần nữa thì cửa sổ đang có hiện lên.
- Giao diện nằm ở `ui/`: `styles.css` là màu của từng bước, hai kiểu và phần dùng chung; `home.js` và `css/home.css` là trang chủ, hộp đồ chơi, kéo thả file; `css/stepN.css` là phần riêng của từng bước (Bước 9 đến 13 chung `steps9-13.css`, `more_steps.js`, `disk_room.js` và `ram_room.js`).

## 13 công cụ
1. **Bước 1 — Tải video, ảnh (YouTube, Facebook, TikTok, Instagram, X…):** MP4 (`Tốt nhất/1080p/720p/480p`) hoặc `MP3 192kbps`, nhiều link một lúc, cả danh sách phát. Với YouTube còn tự ưu tiên tiếng gốc và tải phụ đề `.srt` (VI/EN).
   - **Ảnh:** dán link bài đăng công khai của Instagram hoặc Threads là tải ảnh ở cỡ lớn nhất trang đưa ra; bài nhiều ảnh, hoặc lẫn ảnh với video, thì lấy đủ. Ảnh dọc 3:4 thì Instagram chỉ cho người chưa đăng nhập xem bản 4:5 (1080×1350), mất một dải mỏng ở trên và dưới. Ảnh trong bình luận thì không tải được: bản web của Instagram không đưa ra.
   - Bước này chỉ tải về. Vietsub và lồng tiếng là việc của Bước 8, làm sau khi đã chọn clip.
   - Đã thử tải được: YouTube, Facebook, TikTok, Instagram, X, Threads, Douyin, Xiaohongshu, Kuaishou, Bilibili, Dailymotion, Rumble, 9GAG, Pinterest, Weibo, Telegram, Tumblr, Google Drive, Twitch, SoundCloud, VnExpress, Tuổi Trẻ, Thanh Niên, Người Lao Động, Znews, VietNamNet, The Guardian và nhiều trang khác.
   - Không tải được: bài riêng tư, nhóm kín, clip phải đăng nhập hoặc trả phí, phim có khóa bản quyền; các trang bắt đăng nhập, chặn phần mềm tải hoặc vừa đổi cách phát (Vimeo, Snapchat, Newgrounds, VTV…).
   - Link không đọc được vẫn nằm trong danh sách, kèm lý do bằng tiếng Việt; bấm **Thử lại** để đọc lại. Douyin và Xiaohongshu tạm chặn khi mở nhiều link liền nhau: đợi vài phút rồi bấm Thử lại.
   - Đọc xong link nào thì tải luôn link đó, không đợi cả danh sách. Bấm **Dừng** thì cả đọc lẫn tải đều dừng; **Thử lại** để làm tiếp.
   - Nhiều link YouTube thì vài link đầu chạy liền, các link sau giãn ra cách nhau 8 giây, để YouTube khỏi nghi là robot. Lỡ bị chặn thì app thôi hỏi các link YouTube còn lại, link trang khác vẫn chạy. Lúc đó để YouTube nghỉ một lúc rồi bấm Thử lại; app không lách được lần chặn này.
   - Clip dọc (Reels, Shorts, TikTok): `1080p` là 1080×1920. Bài có nhiều video: mỗi video là một mục riêng. Tiêu đề quá dài (caption Facebook) được tự rút ngắn khi đặt tên file, vì Windows chỉ cho tối đa 255 ký tự.
   - Dán lố hoặc dán trùng: mỗi clip chỉ giữ một link, kể cả khi hai link nhìn khác nhau (link rút gọn, có đuôi chia sẻ). Clip đang chờ hoặc đã tải với cùng chất lượng, cùng thư mục thì không tải lại; muốn tải lại thật thì xóa file trước.
   - Netflix, Disney+, Prime Video, HBO Max, Apple TV, Hulu khóa bản quyền nên không tải được; app báo thẳng lý do.
   - Tải lại một clip đã có: cùng cỡ thì giữ file cũ, khác cỡ hoặc khác chất lượng thì lưu thêm một file có cỡ trong tên (`… 1080x1920.mp4`, `… 480p.mp4`). Tải thêm MP3 không đụng tới MP4 đã có.
   - YouTube vẫn chọn file theo cách cũ; `Tốt nhất` lấy bản MP4 mở được trên mọi máy, tối đa 1080p. Trang khác thường không ghi cỡ của từng file, nên app xếp hạng rồi lấy bản gần chất lượng đã chọn nhất thay vì báo lỗi.
   - Danh sách tải được nhớ lại khi tắt app (`danh_sach_tai.json` cạnh app, tối đa 200 mục). Clip đang tải dở thì hiện **Đã dừng**, bấm Thử lại để tải tiếp. Chưa có danh sách thì app đưa vào các video đang có trong thư mục lưu.
   - Trang mà yt-dlp không tự đọc được thì dùng phần đọc riêng của app ở `tools/site_readers`.
   - Bộ tải: app dùng `bin\yt-dlp.exe` cạnh app trước; không có thì dùng bản cài trong Python (Python 3.10 chỉ dừng ở bản 2026.10.21). ffmpeg và Node.js cũng vậy: có trong `bin` thì dùng trước. Khi nhiều trang bỗng không tải được, vào Bước 4 → **Phần mềm** để cập nhật bộ tải.
2. **Bước 2 — Xóa watermark (Chữ, Ảnh, Video):**
   - **Chữ:** Soi & xóa ký tự ẩn (`U+200B`, `U+202F`, homoglyph, em-dash, Markdown).
   - **Ảnh:** Soi sâu chứng thư `C2PA` (CBOR: AI tạo, model, giờ tạo, tổ chức ký), xóa sạch về `0` metadata + cọ tẩy / khung góc / so sánh `Trước ⇄ Sau` + dán `Ctrl+V`.
   - **Video:** Xóa `Metadata / C2PA / Encoder` siêu nhanh không giảm chất lượng (WebM và AVI cũ phải nén lại thành MP4 nên lâu hơn), hoặc tẩy logo hiển thị (`delogo` / `blur` / `crop`) có xem trước `Trước ⇄ Sau`.
3. **Bước 3 — Chuyển đổi file (làm ngay trên máy):** `PDF ↔ Word (.docx) ↔ PowerPoint (.pptx)` (2 chế độ ảnh nét & sửa chữ), `PDF → PNG/JPG/TXT`, cắt & gộp PDF, `Ảnh ↔ PDF/PPTX/WebP/ICO`, `Video ↔ GIF/MP3/WAV/MP4`.
4. **Bước 4 — Driver & phần mềm:** có 3 mục **Driver**, **Phần mềm**, **Kiểm tra máy**.
   - **Driver:** tự dò driver mới mỗi lần mở app, rồi cứ 6 giờ một lần khi app đang mở (tắt được ở nút **Tự dò**). App không dùng Windows Update: hỏi thẳng NVIDIA và Microsoft Update Catalog, trang tải công khai nơi Intel, Realtek… gửi driver đã được Microsoft ký. App chỉ dò, cài bản nào là do bạn chọn.
     - Trước khi cài, app kiểm tra chữ ký và đúng mã thiết bị; cài xong thì đọc lại phiên bản đang chạy rồi mới báo xong. Windows hỏi quyền quản trị một lần cho cả lượt. Driver NVIDIA thì app tải bộ cài chính hãng rồi mở ra cho bạn bấm, bộ cài đó hỏi quyền thêm một lần.
     - App không đụng tới BIOS, firmware và driver ổ đĩa, vì hỏng những thứ đó là máy không khởi động được. Bản không muốn cài thì bấm dấu × ở cuối dòng để bỏ qua.
     - Driver mới bị lỗi: bấm **Quay lại driver cũ**, bấm đúp vào thiết bị, mở thẻ Driver rồi bấm Roll Back Driver. **Sao lưu & khôi phục** chép mọi driver đã cài thêm ra thư mục riêng, để dành khi cài lại Windows; bản cũ Windows còn giữ cũng được chép theo nên có thể nặng hơn 10 GB, dọn **Driver cũ** ở Bước 13 trước thì nhẹ hơn. Khôi phục chỉ nhận đúng thư mục đã sao lưu, dừng giữa chừng được.
   - **Phần mềm:** xem phần mềm nào trong máy có bản mới rồi cập nhật một lượt qua `winget` của Microsoft; cài nhanh vài phần mềm hay dùng. Bộ tải video của app (yt-dlp) cũng cập nhật ở đây.
   - **Kiểm tra máy:** cấu hình cả máy (Windows, bộ xử lý, từng thanh RAM, card đồ họa, màn hình, bo mạch, BIOS, mạng) và từng ổ đĩa: cắm ở khe nào, đã chạy bao nhiêu giờ, bao nhiêu năm, còn dùng khoảng bao lâu, độ bền còn lại, nhiệt độ, đã ghi bao nhiêu TB, có chỗ hỏng không. Không cần quyền quản trị. **Copy thông tin** chép hết thành chữ để gửi cho người giúp mình.
     - **Đo tốc độ mọi ổ:** ghi thử một file tối đa 1 GB vào từng ổ có tên (C:, D:…, cả USB và ổ mạng), đọc lại rồi Windows tự xóa, kể cả khi app bị tắt ngang. Ổ trống dưới 600 MB thì không đo.
     - **Còn dùng** là ước tính theo giờ có điện: SSD tính theo độ bền đã mòn từ trước tới giờ, HDD tính theo mức thường bền 5 năm chạy liên tục. Ổ vẫn có thể hỏng sớm hơn.
     - **Khe cắm:** nhiều bo mạch không khai tên khe in trên bo, nên app ghi theo đường nối: M.2 nối thẳng CPU hay qua chipset. Số cổng SATA đếm từ 1 theo Windows, có thể lệch với số in trên bo.
     - "Đã chạy" là thời gian có điện cộng dồn, không phải ngày mua. USB và nhiều hộp ổ cắm ngoài không cho đọc số liệu này. SSD SATA mỗi hãng ghi một kiểu nên có ổ thiếu độ bền hoặc số TB đã ghi.
5. **Bước 5 — Bóc băng phụ đề (Whisper, chạy trên máy):** nghe lời nói trong video hoặc file tiếng rồi chép thành phụ đề, bằng card đồ họa NVIDIA hoặc CPU. Lấy được video vừa tải ở Bước 1, lưu `.SRT` / `.VTT` / `.TXT`, **Gắn mềm** hoặc **Ghi cứng vào video** (có tiến độ và nút Dừng), hoặc bấm **Dịch sang tiếng Việt** để sang Bước 8. Câu dài được cắt thành phụ đề ngắn, xem **Cắt câu** ở Bước 8.
6. **Bước 6 — Cắt & ghép clip:** cắt nhanh không nén lại (đoạn dưới 3 phút mà bắt đầu giữa hai khung chính thì app nén nhẹ để đúng từng giây), nén theo dung lượng (`8MB Discord`, `25MB Zalo`, tự nhập MB) hoặc theo chất lượng, ghép nhiều clip khác cỡ, tách khung hình thành PNG/JPG.
7. **Bước 7 — Tách nền & đổi cỡ ảnh:** xóa phông nền thành PNG trong suốt ngay trên máy (**Tự động** cho người và vật, **Nền một màu** cho phông trơn), và đổi cỡ nhiều ảnh theo mẫu YouTube/Avatar/TikTok/Roblox.
8. **Bước 8 — Vietsub & lồng tiếng:** có 4 mục **Video trên web**, **Video trong máy**, **Dịch chữ**, **Dịch khi copy**.
   - **Video trên web:** nghe âm thanh máy đang phát (mọi trang, kể cả video không có phụ đề), dịch từng câu ngay lúc người ta đang nói và hiện trên thanh phụ đề nổi 2 dòng, chậm khoảng 0,4–0,6 giây. Lưu lại được thành `.SRT`.
   - **Phụ đề ngay trong trang YouTube** (`Vietsub_Browser_Extension`): cài một lần vào Chrome hoặc Edge, ở Video trên web → Tùy chọn → **Cài tiện ích**. Video thường được dịch trước cả bài, livestream chậm khoảng 0,1 giây, xem toàn màn hình vẫn có.
   - **Video trong máy:** chọn video, file tiếng hoặc file `.SRT` có sẵn, bấm **Tạo Vietsub**, sửa chữ, rồi **Ghép phụ đề** hoặc **Lồng tiếng**.
     - Phụ đề đi theo clip đang chọn. Chọn clip khác thì phụ đề cũ được cất đi; lỡ chọn nhầm thì chọn lại clip trước là có lại (cho tới khi dịch xong clip mới).
   - **Cắt câu (Bước 5 và Bước 8, trong Tùy chọn):** phụ đề hiện từng câu ngắn chạy theo lời nói, không đổ cả đoạn dài lên màn hình.
     - `Kiểu YouTube`: 1–2 dòng, mỗi dòng tối đa 40 ký tự (30 với clip dọc). `Một dòng ngắn`: kiểu TikTok. `Nguyên câu dài`: không cắt. Đổi lúc nào cũng được, không phải bóc băng hay dịch lại; chữ đã sửa tay được giữ. Sửa ở mục **Bản dịch** thì bản song ngữ, `.TXT` và giọng lồng tiếng cũng theo chữ mới.
     - Chỗ ngắt: hết câu, dấu phẩy, chỗ người nói nghỉ, trước các từ nối; không cắt giữa từ ghép. Danh sách từ nằm ở `tools/subtitle_lexicon.py`.
     - App dịch trọn câu rồi mới cắt. File `.srt/.vtt` nạp vào: câu nào đã trọn thì giữ nguyên thời gian, câu bị xé qua nhiều dòng thì được nối lại để dịch. File đã là tiếng Việt thì dùng luôn, không cần Google Dịch.
     - **Nền sau chữ**: chữ trắng trên nền đen mờ ôm sát từng dòng; tắt đi thì thành chữ trắng viền đen. **Cỡ chữ** 100% bằng cỡ mặc định của YouTube. Ở clip dọc, phụ đề nằm cao hơn để không bị chữ của TikTok/Shorts che.
     - Google Dịch tạm chặn vì gọi quá nhiều: app báo rõ đã dịch được bao nhiêu câu, bấm dịch lại sau ít phút là chạy tiếp từ câu đó.
   - **Lồng tiếng (mục Video trong máy):** sau khi tạo Vietsub, chọn **Lồng tiếng** ở cuối trang để giọng AI đọc phụ đề đã dịch và ghép vào clip.
     - Giọng: `Nữ — Hoài My`, `Nam — Nam Minh` (Microsoft Edge, cần có mạng; máy không có `edge-tts` thì chỉ còn Chị Google) hoặc `Nữ — Chị Google` (chỉ cần mạng). Có nút **Nghe thử**. Khi máy chủ giọng Edge lỗi, app tự đọc lại cả clip bằng Chị Google và báo rõ trong thông báo.
     - Giọng đọc theo trọn câu, không theo từng dòng phụ đề đã cắt; câu dài hơn khoảng trống thì đọc nhanh hơn (tối đa ×1.5 với Edge, ×1.6 với Google), phần còn lố được bù ở đoạn nghỉ. Riêng mấy câu sát cuối clip có thể đọc sớm hơn và nhanh tới ×2 để không bị cụt.
     - **Tiếng gốc**: chọn % còn lại lúc giọng lồng đang đọc (0 = tắt hẳn). **Giữ nhạc lúc nghỉ**: tiếng gốc chỉ nhỏ lại khi có người nói. Âm lượng giọng lồng tự cân theo âm lượng clip.
     - **Kèm phụ đề**: ghi cứng luôn phụ đề lên video lồng tiếng. File ra: `<tên>_longtieng.mp4` trong thư mục Vietsub; nếu file cũ đang mở ở trình phát thì bản mới tên là `… (2).mp4`.
9. **Bước 9 — Video ngắn TikTok:** đổi video ngang sang khung dọc `9:16`, `4:5` hoặc vuông (nền mờ, đầy khung, nền đen), viết chữ to chạy theo từng lời nói, tự bỏ chỗ im lặng, đổi tốc độ, thêm tiêu đề.
   - Chữ lấy từ lời nói trong clip, để nguyên tiếng hoặc dịch sang tiếng Việt. Bấm **Nghe trước** để sửa chữ sai trước khi xuất. Ảnh xem trước là đúng khung hình sẽ ra.
10. **Bước 10 — Chữ thành giọng nói:** dán bài viết, app đọc thành MP3 hoặc WAV, kèm `.srt` nếu cần. 9 thứ tiếng, giọng nam và nữ, chỉnh nhanh chậm và trầm bổng. Dòng bắt đầu bằng `Nam:` hoặc `Nữ:` thì đọc bằng giọng đó.
11. **Bước 11 — Chỉnh âm thanh:** lọc tiếng ồn (app tự tìm chỗ không ai nói để học tiếng ồn), cho giọng rõ và to đều như YouTube, thêm nhạc nền tự nhỏ lại khi có người nói. Hình của video giữ nguyên. Nghe thử **Bản gốc** và **Sau khi chỉnh** tại chỗ.
12. **Bước 12 — Đổi tên file:** dọn tên rác khi tải về (lượt xem, mã `[abc123]`, #hashtag), đánh số, bỏ dấu, thay chữ cho nhiều file một lượt. Xem trước tên mới, đổi xong vẫn hoàn tác được.
13. **Bước 13 — Dọn ổ đĩa & RAM:** có 5 mục.
    - **File rác:** driver cũ đã được thay, bộ nhớ đệm của trình duyệt, phần mềm và game, file tạm quá 7 ngày, báo cáo lỗi, Thùng rác. Bấm **Xem file** để biết sẽ xóa gì. Xóa hẳn, không qua Thùng rác. Mật khẩu, lịch sử, đăng nhập và file của bạn không bị đụng tới. Phần mềm nào đang mở thì được chừa lại.
    - **Cây thư mục:** bấm vào một ổ đĩa để xem thứ gì nặng nhất, mở từng thư mục như TreeSize. Dung lượng là chỗ thật trên đĩa. Thứ có ổ khóa là của Windows hoặc phần mềm nên không cho xóa.
    - **File nặng nhất** và **File trùng:** 200 file lớn nhất, và các bản giống hệt nhau dù khác tên (nhóm nào cũng giữ lại ít nhất một). Ba mục này chỉ đưa vào Thùng rác, lấy lại được.
    - **RAM:** xem app nào giữ nhiều RAM nhất và giảm tải cho RAM.
      - **Làm nhẹ:** lấy lại phần RAM của app đã đứng yên từ 10 giây. App vẫn mở, không mất gì, chỉ chậm hơn một chút ở lần dùng lại đầu tiên. Hai app bạn vừa dùng, Roblox, FiveM, Overwatch, World of Warcraft và game cài từ Steam, Epic, Riot, Garena, Xbox, HoYoPlay, EA, Ubisoft không bị đụng tới. App không xóa cache RAM: đó là file vừa dùng được giữ sẵn, Windows tự nhả khi app cần, xóa đi RAM không nhẹ hơn mà máy còn chậm lại.
      - **Nén RAM:** Windows ép nhỏ phần ít dùng ngay trong RAM. Windows 11 vốn bật sẵn, nhưng các bộ tối ưu Windows hay tắt nó. Có tác dụng ngay, máy bớt phải ghi từ RAM ra ổ đĩa.
      - **Thêm bộ nhớ ảo:** chỉ hiện khi Windows đã báo hết bộ nhớ trong 30 ngày qua, tức là lúc app hay tự tắt. App mượn thêm chỗ trên một ổ SSD gắn trong máy, khởi động lại máy mới có tác dụng.
      - Hai mục trên hỏi quyền quản trị một lần và có nút **Trả lại như cũ**.
      - **Đóng** một app là bấm nút X giúp bạn, app vẫn hỏi lưu file như thường. **Tắt hẳn** chỉ hiện khi app bị treo hoặc chỉ còn chạy ngầm. Đang có lệnh chạy dở ở bên trong thì không cho tắt ngang.

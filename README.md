# yaris-cross-releases
Bản cài APK của My Car (app cá nhân). Không có mã nguồn.

`gia-xang/gia-xang.json`: giá bán lẻ xăng Petrolimex theo từng kỳ điều chỉnh, để
app tự điền đơn giá khi ghi lần đổ xăng. Tác vụ "Giá xăng" chạy hai lần mỗi ngày
và thêm kỳ mới khi Petrolimex công bố.

`bien-bao/cat-du-lieu.py`: cắt camera, biển báo (QCVN 41:2019), giới hạn tốc độ,
cấm vượt, cấm quay đầu của Việt Nam từ bản trích OpenStreetMap (Geofabrik). Tác vụ
"Biển báo" chạy mỗi tuần và ghi đè `bien-bao.json.gz` ở bản phát hành `bien-bao`.
Dữ liệu © những người đóng góp OpenStreetMap, giấy phép ODbL.

# Báo cáo Day 24 · Track 3 · Pham Nguyen Khoa · 2A202603795

Fork: https://github.com/Neronmen/K5-L3B-Track3-Day24-PhamNguyenKhoa-2A202603795-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: (mã commit ghi ở bản cập nhật sau thí nghiệm)

Cơ sở: lần chạy `dev` (fault 0) có 370 `requests` cho 100 case (khoảng 3,7 lời gọi mỗi case).
`RetryPolicy` mặc định: tối đa 3 lần thử, chỉ retry lỗi transient (`503 ... try again`).
Agent dùng `gateway.try_call`, nên khi một nguồn hết retry, case **tự hạ cấp** thành
`insufficient_evidence` ngay trong `solve_case` thay vì để CLI ghi fallback. Vì vậy cột
`fallback_cases` của CLI được dự đoán là 0; số case bị hạ cấp được đếm riêng trong `outputs/`.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 (0 case hạ cấp) | Không có lỗi tiêm, mỗi request đi đúng 1 lần tới server. |
| `fault=0.05` | khoảng 20 (370 × 0,05 ÷ 0,95 ≈ 19) | 0 (0 case hạ cấp) | Xác suất một request lỗi cả 3 lần là 0,05³ ≈ 0,0125 %, tức kỳ vọng ≈ 0,05 request trên 370: retry che hết. |
| `fault=0.2` | khoảng 90 (370 × (0,2 + 0,04) ≈ 89) | 0 CLI fallback, khoảng 3 case hạ cấp | 0,2³ = 0,8 % request hết cả 3 lần → kỳ vọng ≈ 3 request thất bại; mỗi lần như vậy làm 1 case hạ cấp `insufficient_evidence`. |

Dự đoán thêm: `server_calls` = `requests` + `retries`, nên ở `fault=0.2` lớn hơn `requests` khoảng 90.

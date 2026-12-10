# Báo cáo Day 24 · Track 3 · Pham Nguyen Khoa · 2A202603795

Fork: https://github.com/Neronmen/K5-L3B-Track3-Day24-PhamNguyenKhoa-2A202603795-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `fd25ced` (commit lúc 2026-12-10 09:33:13 UTC; lần chạy `fault=0` đầu tiên trong
`results/runs.csv` có `at` = 2026-12-10T09:33:34Z).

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

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- `fault=0` và `fault=0.05`: đúng. `fault=0.05` đo được 23 retries (dự đoán ≈ 19–20), 0 failures,
  0 case hạ cấp.
- `fault=0.2`: `retries` đo được **65**, thấp hơn dự đoán ≈ 89. Lỗi tiêm của server là ngẫu nhiên
  theo từng lời gọi (`random() < fault_rate`, không có seed). Tỷ lệ lỗi thực tế của lần chạy này là
  (65 retries + 2 lần thử cuối thất bại) ÷ 431 `server_calls` ≈ 15,5 %, thấp hơn mức danh nghĩa 20 %.
  Dự đoán của mình dùng giá trị kỳ vọng, nhưng với ≈ 370 request thì độ lệch chuẩn của số retry
  là ≈ 9, nên một lần chạy có thể lệch khỏi giá trị kỳ vọng như vậy. Muốn so chắc hơn cần chạy
  nhiều lần.
- Số case hạ cấp ở `fault=0.2`: đo được **2** (dự đoán ≈ 3), `failures.transient` = 2. Đúng cơ chế:
  mỗi request hết 3 lần thử làm đúng 1 case hạ cấp. `fallback_cases` của CLI = 0 đúng dự đoán, vì
  `try_call` bắt lỗi trong agent.
- `requests` ở `fault=0.2` là 366, không phải 370 như dự đoán. Lý do: 2 case hạ cấp dừng ngay khi
  nguồn lỗi, nên không gọi các tool phía sau (ít hơn 4 request).

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | 690e531cf2ae | 370 | 370 | 0 | 0 | 0 |
| `fault=0.05` | 690e531cf2ae | 370 | 393 | 23 | 0 | 0 |
| `fault=0.2` | 690e531cf2ae | 366 | 431 | 65 | 2 | 0 |

Số case hạ cấp do nguồn lỗi (đếm trong `outputs/` sau mỗi lần chạy): `fault=0`: 0; `fault=0.05`: 0;
`fault=0.2`: 2 (`L3A_MOCK_041`, `L3A_MOCK_057`).

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Ở `fault=0.05`, 23 lần retry che toàn bộ lỗi:
  `failures` = 0, 0 case hạ cấp, 100 % case giữ kết luận như ở `fault=0`. Ở `fault=0.2`, 65 lần
  retry che được 65 trên 67 lần thử lỗi (≈ 97 %). Còn 2 request lỗi cả 3 lần (`failures.transient`
  = 2), nên 2/100 case bị hạ cấp. Vậy với 3 lần thử, mức che lỗi đủ cho fault 0,05 (0 case mất)
  nhưng không đủ cho fault 0,2 (2 case mất).
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** Mỗi lần retry là
  một lời gọi thật tới server (bị audit, sinh `evidence_ref` mới không được trích), nhưng không
  phải request logic mới. Vì `cache_hits` = 0, `server_calls` = `requests` + `retries`.
  `fault=0.05`: 393 − 370 = 23 = `retries`. `fault=0.2`: 431 − 366 = 65 = `retries`
  (tức nhiều hơn 17,8 %). Ở `fault=0` hai số bằng nhau (370 = 370).
- **Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case?**
  `L3A_MOCK_041`: `get_shipment` lỗi cả 3 lần. Case ra `insufficient_evidence` / `needs_investigation`,
  confidence 0,2, chỉ trích ref `get_order` đã nhận, thay vì kết luận đúng `unsupported_claim` (0,85)
  như ở `fault=0`. `L3A_MOCK_057`: `get_order` lỗi cả 3 lần, không có evidence nào, nên case ra
  `insufficient_evidence` thay vì `late_delivery_logistics` (hoàn 25,89 BRL). Ở điều kiện này, cả 2
  case đều mất điểm nghiệp vụ, nhưng không có dữ liệu nào bị bịa. Bài nộp được chấm trên lần chạy
  `final` ở fault 0 (0 case hạ cấp).

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Trên 11 kịch bản giả lập: naive crash 8/11, resilient crash 0/11 (7 OK, 4 FALLBACK có kiểm soát).

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- `server_503_twice`: naive crash ngay ở lời gọi thứ 1 (`503 service unavailable`). Bản resilient
  dùng `classify()` để xếp chuỗi `503` / `unavailable` vào `ErrorKind.TRANSIENT` (qua
  `TRANSIENT_MARKERS`). Sau đó `_call_with_retry` thử lại với exponential backoff + jitter
  (`RetryPolicy.delay`), tối đa `max_attempts=3`. Kết quả OK sau 2 retry (4 calls).
  Đây cũng là cơ chế che 23 lỗi ở `fault=0.05` (mục 1).
- `duplicate_calls`: naive gửi 5 lời gọi tới server; resilient chỉ gửi 2 (dedup 3). Lý do:
  `idempotency_key(case_id, tool, args)` cho cùng key, nên lời gọi trùng nhận kết quả từ cache
  `_results` hoặc ghép vào lời gọi đang chạy (`_inflight`).

## 3. Phân tích 3 case

Ref lấy từ lần chạy `final` (fault 0).

### 3.1 Một case `insufficient_evidence`

`L3A_MOCK_007`. Khách nói: "I paid for order 17730abfa8d9d28e57620c6e99043790 and never heard back."
Coordinator giao `LOOKUP_ORDER` cho order-agent. `get_order` trả `data.found=false` cùng warning
"entity not found in source system" (ref `ev_MOCK_qO9QP8aLlSPdygyzzxet5b7_-4PDrykh`). Order-agent
handoff `ORDER_NOT_FOUND`, coordinator dừng: không gọi `get_payments` với một đơn không tồn tại, không
tin số tiền khách nói. Kết luận: `insufficient_evidence`, `needs_investigation`, confidence 0,4,
hoàn 0 BRL, hành động `REQUEST_MORE_INFORMATION` + `ESCALATE_TO_MANUAL_REVIEW`. Trích đúng 1 ref vắng
mặt. Case này không phải `unsupported_claim` vì không có evidence nào **nói ngược** lời khách; chỉ là
không có evidence để kết luận.

### 3.2 Một case có `data_conflicts`

`L3A_MOCK_021`. Khách nói đơn "arrived 22 days late". Các agent và evidence:

- order-agent `get_order` (`ev_MOCK_ieD3QBE2nS1DTckZ-6WTyj72KxFFpp28`):
  `order_delivered_customer_date` = 2018-01-08 17:35, hạn ước tính 2017-12-18.
- shipment-agent `get_shipment` (`ev_MOCK_BIYVpfSuIBk5zjNRVDFYFDGMA0bbBpeO`):
  `delivered_at` = 2018-01-09 19:35, `handed_to_carrier_at` = 2017-11-29 18:59.

Hai nguồn lệch nhau 1 ngày. Policy-agent gọi `get_policy("data_sources")`
(`ev_MOCK_KMeS_Jd1W1z2MHGCd0WENTX0KsrIqK1g`): "Carrier tracking (shipment) is authoritative". Coordinator
dùng 2018-01-09 và ghi `data_conflicts` = {`field`: `delivered_at`, `sources`: [`order`, `shipment`],
`selected_source`: `shipment`, `resolution_code`: `CARRIER_TRACKING_AUTHORITATIVE`}.

So theo ngày lịch, giao trễ 22 ngày (09/01 so với 18/12): lời khách khớp nguồn shipment, còn nguồn
order chỉ cho 21 ngày. Item lookup `get_order_items` (`ev_MOCK_jxqCSkdCqejsH6Os3Sf6XDiHW70tkCyT`) cho
`shipping_limit_date` = 2017-12-04 03:31. Seller bàn giao 29/11, trước hạn, nên lỗi thuộc hãng vận
chuyển. Policy `late_delivery` (`ev_MOCK_UQe2BTPYZUg-6NAM7XHS8YSz-izHtO89`) quy định hoàn tổng freight.

Kết luận: `late_delivery_logistics`, confidence 0,9, hoàn 14,10 BRL (entity = order_id), bên chịu
trách nhiệm `logistics_provider` / `carrier_loggi`. Ở case này xung đột nguồn không đổi kết luận
(cả hai nguồn đều trễ). Nhưng nếu chọn sai nguồn ở một case trễ đúng 1 ngày, kết luận sẽ đổi giữa
`unsupported_claim` và `late_delivery_*`.

### 3.3 Một case bạn làm sai hoặc không chắc

`L3A_MOCK_005` (không chắc). Khách nói: "item out of stock and I was charged anyway." Các agent và
evidence:

- order-agent `get_order` (`ev_MOCK_zdpv0KUrEx6zJ5Gtb66_ZZtcstb_65rZ`): `order_status=unavailable`.
- `get_order_items` (`ev_MOCK_6kYw6D-DRWFvKmrqv0c4Anuzd03mnBG-`): `items: []`.
- payment-agent `get_payments` (`ev_MOCK_N-BMGLkgnC6cWIyBc7g9Ey2bfWRP6jgm`): 1 capture 245,66 BRL.
- policy `refund` (`ev_MOCK_y_VwS-0vL6RU3F_UbvBkP_dGpCdWjQgg`): hoàn toàn bộ, entity `order_id`.

Kết luận: `unavailable_order_paid`, hoàn 245,66 BRL, confidence 0,9. Phần **không chắc** là bên chịu
trách nhiệm. Mình chọn `platform` vì `items: []` nên không có `seller_id` để gán cho seller, và policy
không nói rõ ai chịu trách nhiệm. Nếu đáp án là `seller` với `party_id=null` thì case này mất điểm
ở phần trách nhiệm (9 case `unavailable_order_paid` cùng bị ảnh hưởng). Cách sửa: hỏi thêm
`get_policy` nếu có topic về trách nhiệm, hoặc xem phản hồi của scorer trên phân vùng public.

Lỗi mình đã làm sai và đã sửa: trong lần chạy `fault=0.2`, case `L3A_MOCK_057` bị lỗi `get_order`
nên chưa có ref nào. Verifier hạ cấp đúng thành `insufficient_evidence`, nhưng ghi nhầm lý do là
`VERIFIER_CITED_REF_NOT_FROM_THIS_CASE` thay vì lỗi nguồn. Mình tách invariant thành hai: "ref trích
phải thuộc case" và "kết luận khác `insufficient_evidence` phải có ref". Sau khi sửa,
`workflow_sha` đổi từ `690e531cf2ae` thành `5822a6631ac2`, nên mình chạy lại `final` ở fault 0. Kết
quả không đổi: 370 requests, 0 retries, 0 fallback, cùng phân bố 11 loại vấn đề.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | 11 loại vấn đề xuất hiện gần đều (9–10 case mỗi loại) và mỗi case chỉ có 1 vấn đề, nên luật if/else theo `order_status` đủ dùng. Dữ liệu thật có thể có nhiều vấn đề trong một đơn (vừa trễ vừa thu thừa), khi đó hệ của mình chỉ báo 1 `primary_issue`. |
| Lời khiếu nại sinh từ mẫu câu | Bộ phân loại từ khoá (`PAYMENT_WORDS`, `DELIVERY_WORDS`) định tuyến đúng cả 100 case vì 100 lời khiếu nại chỉ có 18 mẫu câu tiếng Anh khác nhau (khi bỏ id và số). Với tin nhắn thật (tiếng Bồ Đào Nha, mơ hồ, nhiều ý), việc định tuyến sẽ sai nhiều hơn và cần LLM qua `llm_gateway` kèm rule fallback. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi chỉ là 503 độc lập theo từng lời gọi, nên kết luận "3 lần thử che hết lỗi ở fault 0,05" chỉ đúng với lỗi độc lập. Lỗi thật thường theo đợt (outage nhiều giây), khi đó backoff tối đa 8 s và 3 lần thử có thể không đủ, và số case hạ cấp sẽ cao hơn mức 2/100 đo ở fault 0,2. |
| Chấm bằng scorer so với đáp án có sẵn | Các lựa chọn không có trong policy (bên chịu trách nhiệm của đơn `unavailable`, `entity_id` của dòng thu thừa, mức confidence) được chấm theo đáp án của người ra đề, không theo lý lẽ nghiệp vụ. Vì vậy điểm phản ánh mức khớp với quy ước của bộ case, chưa phải chất lượng xử lý khiếu nại thật. |

## 5. Ghi nhận hỗ trợ

- AI: Claude Code (Anthropic), dùng để đọc đề và tài liệu của repo, gợi ý khung `workflow.py`
  (chia agent, luật phân loại, verifier) và soạn nháp `ARCHITECTURE.md` cùng báo cáo. Mình tự chạy
  lại, kiểm từng luật với output và trace, và tự đối chiếu số đo với `results/runs.csv`.
- Tài liệu: README, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`, `RUBRIC.md`,
  `RULES.md`, schema trong `contracts/`.
- Người đã trao đổi: không có.

## 6. Bonus (nếu làm)

Không làm.

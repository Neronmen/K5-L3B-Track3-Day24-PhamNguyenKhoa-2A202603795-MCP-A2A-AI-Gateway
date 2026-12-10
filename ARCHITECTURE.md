# Architecture Record · Day 24 · Track 3

Thiết kế của `src/student_agent/workflow.py` (hàm `solve_case`). Hệ chỉ dùng luật (không LLM):
lời khách chỉ dùng để **định tuyến**, mọi kết luận dựa trên evidence MCP và nội dung `get_policy`.

## 1. System overview

```text
inputs/<case_id>.json
      │  (CLI ghi case_received)
      ▼
Coordinator ── classify_claim(message) → route: payment | delivery | refund | unknown
      │
      ├─► Order agent ─────── get_order ──► found=false? → insufficient_evidence (dừng)
      │                         │
      │         order_status ───┼── canceled    → Payment agent + Refund agent → Policy(refund | refund_sla)
      │                         ├── unavailable → Item lookup + Payment agent  → Policy(refund)
      │                         ├── delivery    → Shipment agent [+ Policy(data_sources) nếu lệch nguồn]
      │                         │                 → nếu trễ: Item lookup → Policy(late_delivery)
      │                         └── payment     → Item lookup + Payment agent  → Policy(payments)
      ▼
Finding (primary_issue, status, confidence, refund_lines, parties, actions, conflicts)
      ▼
Verifier (không gọi tool) ── PASS | DOWNGRADED_<lý do> → verification_completed
      ▼
build_output → outputs/<case_id>.json   (CLI ghi case_finalized)

Mọi lời gọi tool: agent → CaseContext.fetch → ResilientGateway.try_call (idempotency, retry,
timeout) → MCP Evidence Gateway. Mỗi evidence nhận về → trace tool_result_consumed.
```

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | `case` (case_id, referenced_order_ids, customer_message) | Định tuyến theo `order_status` và loại claim; giao việc; ghép `Finding`; dựng output | `task_assigned` cho từng agent; output cuối |
| Order/item | `order_id` | Gọi `get_order`, `get_order_items`; báo đơn có tồn tại, trạng thái, item, seller, `shipping_limit_date`, tổng tiền hàng + ship | `handoff` `ORDER_FOUND` / `ORDER_NOT_FOUND`, `ITEMS_FOUND` / `NO_ITEMS` |
| Payment | `order_id`, tổng kỳ vọng (price + freight) | Gọi `get_payments`; tính tổng capture; phát hiện capture trùng (cùng `authorization_id` và cùng số tiền), thu thừa, trả nhiều phần hợp lệ | `handoff` `DUPLICATE_CAPTURE` / `OVERCHARGE` / `VALID_SPLIT` / `RECONCILED` |
| Shipment | `order_id` | Gọi `get_shipment`; cung cấp `handed_to_carrier_at`, `delivered_at`, `estimated_delivery_date`, `carrier_id` | `handoff` `SHIPMENT_FOUND` / `SHIPMENT_NOT_FOUND` |
| Refund | `order_id` | Gọi `get_refunds`; trạng thái hoàn tiền, `expected_by`, `refund_id` | `handoff` `REFUND_FAILED` / `REFUND_PENDING` / `NO_REFUND` |
| Policy | `topic` | Gọi `get_policy(topic)` cho đúng loại vấn đề; ghi luật được áp | `policy_decided` + `handoff` với mã luật (vd. `SELLER_LATE_HANDOFF`) |
| Verifier | `Finding` + tập ref đã nhận/đã trích | Kiểm các invariant ở mục 6; không gọi tool | `verification_completed` `PASS` hoặc `DOWNGRADED_<lý do>` |

Quyền gọi tool (mỗi agent chỉ gọi tool trong miền của mình):

| Tool | Agent được gọi |
| --- | --- |
| `get_order`, `get_order_items` | order-agent |
| `get_payments` | payment-agent |
| `get_shipment` | shipment-agent |
| `get_refunds` | refund-agent |
| `get_policy` | policy-agent |
| `get_seller`, `get_customer`, `get_product` | không agent nào gọi (không cần cho 11 loại vấn đề) |
| (không tool) | coordinator, verifier |

## 3. Giao tiếp giữa các agent

- **Envelope**: mỗi agent là một hàm async nhận `CaseContext` (blackboard của **một** case:
  `case_id`, tập `received`, danh sách `cited`, `entities`) và tham số miền (`order_id`, `topic`).
  Agent trả evidence + phân tích (vd. payment trả `verdict`, `captures`, `captured`, `duplicate`).
- **Correlation**: mọi trace event và mọi lời gọi tool mang `case_id` của case hiện tại;
  `CaseContext` được tạo mới cho mỗi case, CLI gọi `gateway.forget_case` sau mỗi case.
- **Điều kiện handoff**: agent luôn emit `handoff` về coordinator sau khi nhận evidence, kèm
  decision code quan sát được (vd. `ORDER_NOT_FOUND`). Coordinator chỉ gọi agent kế tiếp khi
  cần: đơn không tồn tại thì dừng; giao đúng hạn thì không gọi item lookup.
- **Timeout / vòng lặp**: luồng là DAG cố định (không có vòng lặp, không gọi lại agent);
  timeout 60 s mỗi lời gọi và tối đa 3 lần thử do `ResilientGateway` đảm nhận.
- Trace chỉ chứa event và decision code; không ghi prompt, nội dung suy luận hay dữ liệu cá nhân.

## 4. Evidence lifecycle

1. `CaseContext.fetch` gọi `gateway.try_call(tool, case_id=..., **args)`. Response đã được
   `EvidenceGateway` kiểm theo schema `mcp-evidence-response-v1` (sai thì `invalid_response`).
2. Ref nhận được thêm vào `received` và emit ngay `tool_result_consumed` (actor = agent gọi,
   `tool_name`, `evidence_refs=[ref]`).
3. Khi coordinator kết luận, chỉ các evidence **hỗ trợ kết luận** được `cite()` vào output
   (vd. `refund_failed` trích order + refund + policy `refund_sla`, không trích payment).
4. `found=false` vẫn là evidence: ref của `get_order` vắng mặt được trích cho `insufficient_evidence`.
5. Verifier kiểm mọi ref trích dẫn nằm trong `received` của case này. Evidence không bao giờ dùng
   chéo case (cache idempotency có `case_id` trong key và bị xoá sau mỗi case).

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 (server tiêm `503 service unavailable, try again`) | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`); chuỗi `503`, `unavailable`, `try again` đã có trong `TRANSIENT_MARKERS` | Agent dùng `try_call`: hết retry → `SourceUnavailable` → case hạ cấp `insufficient_evidence` / `needs_investigation`, confidence 0,2, hoàn 0, chỉ trích ref đã thật sự nhận | `verification_completed` + cause `SOURCE_UNAVAILABLE_<TOOL>` |
| Not found (entity thuộc case nhưng không tồn tại) | Không: server trả `found=false` | Kết luận `insufficient_evidence` (confidence 0,4), trích ref vắng mặt | `handoff` `ORDER_NOT_FOUND`, cause `ORDER_NOT_FOUND` |
| Entity ngoài phạm vi case (`outside the scope of case`) | Không (`invalid_request`, cache âm) | Hạ cấp như nguồn lỗi; luôn lấy id từ `referenced_order_ids` để tránh | cause `SOURCE_UNAVAILABLE_<TOOL>` |
| Response sai evidence contract | Không | Hạ cấp, không dùng dữ liệu đó | cause `SOURCE_UNAVAILABLE_<TOOL>` |
| LLM lỗi / timeout / JSON hỏng | Không áp dụng: hệ chỉ dùng luật, không gọi LLM | Rule là đường chính | Không có |
| Source conflict (`order.order_delivered_customer_date` ≠ `shipment.delivered_at`) | Không | Gọi `get_policy("data_sources")` → carrier tracking (shipment) là nguồn chuẩn; kết luận theo shipment | `policy_decided` `CARRIER_TRACKING_AUTHORITATIVE`; `data_conflicts[]` với `selected_source="shipment"` |
| Invalid specialist result (timeline thiếu, tổng refund lệch, ref lạ, seller không có trong entity...) | Không | Verifier hạ cấp về `insufficient_evidence` confidence 0,2 | `verification_completed` `DOWNGRADED_<lý do>` |

Kiểm thử offline: `day24 simulate` và `pytest`. Retry có giới hạn và idempotent; missing evidence
không bao giờ được chuyển thành dữ liệu phỏng đoán.

## 6. Verification invariants

Verifier (`verifier()` trong `workflow.py`) kiểm trước khi chốt; vi phạm đầu tiên → hạ cấp:

1. **Money totals**: `recommended_refund_brl` = tổng `refund_lines[].amount_brl` (làm tròn 2 số,
   tính trong `build_output`); không có dòng âm.
2. **Status/refund/action**: `no_action` ⇒ hoàn 0; `action_required` ⇒ có ít nhất 1 hành động;
   `resolution_actions` không trùng.
3. **Insufficient evidence**: hoàn 0 và confidence ≤ 0,5.
4. **Evidence ownership**: mọi ref trích dẫn thuộc `received` của chính case này.
5. **Claim linkage**: kết luận khác `insufficient_evidence` phải có ít nhất 1 ref.
6. **Responsibility consistency**: mọi `party_type=seller` có `party_id` nằm trong `affected_entities.seller_ids`.
7. **Confidence bounds**: trong [0, 1]; mức cố định theo loại kết luận (0,9 rõ ràng; 0,85 evidence
   ngược lời khách; 0,4 vắng mặt; 0,2 nguồn lỗi/hạ cấp).
8. **Schema**: CLI kiểm output với `l3a-output-v2.schema.json` sau `solve_case`.

Luật nghiệp vụ chính (đều lấy từ `get_policy`):

- Đơn `canceled`: có refund `failed` → `refund_failed` (re-issue `amount`, entity `refund_id`);
  `pending` trong hạn `expected_by` → `refund_pending`, `no_action`; không có refund →
  `canceled_order_paid`, hoàn toàn bộ tiền đã capture, entity `order_id`.
- Đơn `unavailable` → `unavailable_order_paid`, hoàn toàn bộ capture, `seller_ids` rỗng khi `items: []`.
- Thanh toán: cùng `authorization_id` + cùng số tiền → `duplicate_charge` (hoàn capture sau);
  tổng capture > price + freight → `payment_mismatch` (hoàn phần chênh); nhiều capture có tổng
  bằng → `valid_split_payment`; một capture khớp → `unsupported_claim`.
- Giao hàng: trễ khi **ngày lịch** của `delivered_at` > ngày `estimated_delivery_date`. Trễ và
  `handed_to_carrier_at` > `shipping_limit_date` muộn nhất (ngày + giờ) → `late_delivery_seller`,
  ngược lại `late_delivery_logistics`; hoàn tổng `freight_value`. Không trễ → `unsupported_claim`.

## 7. Reproducibility

- Model/config: không dùng LLM (`LLM_PROVIDER` để trống); luật thuần, kết quả tất định.
- Dependency: theo `pyproject.toml` (`pip install -e ".[dev]"`), Python 3.13 trên Windows 11.
- Concurrency: CLI chạy tuần tự 100 case; trong một case các agent gọi tuần tự (không song song).
- Random seed: không có trong `solve_case`; chỉ backoff jitter của `RetryPolicy` và lỗi tiêm của
  server là ngẫu nhiên.
- `RetryPolicy` mặc định: `max_attempts=3`, `base_delay=0.5`, `max_delay=8`, `call_timeout=60`.
- Lệnh: `day24 mock-server` (terminal riêng) → `day24 run --note "final"` → `day24 validate`
  → `day24 package` → `day24 verify --mssv 2A202603795`. Một lần chạy fault 0 mất vài giây,
  fault 0,2 khoảng 45 giây.
- Không ghi API key; `MCP_API_KEY` chỉ nằm trong `.env` (không commit).

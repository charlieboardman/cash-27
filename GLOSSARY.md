# Glossary

One name per concept on screen. Code, API, and database names may differ;
they are listed so the mapping is findable. Exports and the bookkeeper report
keep their own column names (Category, Class, Calc USD) because they are
written for the bookkeeper.

| On screen | Code / API | Notes |
|---|---|---|
| Transaction | `transactions` row, `txn_id` | Shown as "Transaction #123". Not "cash record" or "row". |
| Direct expense | `direct_expense` voucher | Cash paid straight to a vendor. One original payment plus optional payment/refund addenda; shared receipts support the whole voucher family. |
| Correct payment | `PATCH /api/ledger/<txn_id>` | An audited change to the recorded payment before the signed voucher is filed. Saving codes or attaching a receipt cannot change that amount. |
| Also file as a receipt | `use_voucher_as_receipt`, `POST /api/vouchers/<voucher_id>/use-as-receipt` | A vendor-signed direct-expense voucher can also serve as a receipt. Choose it in Review or Ledger, even after filing. It keeps its voucher number. |
| Signout | `signout` voucher | Cash given to a person who returns receipts later. |
| Recipient | `recipient` | The person holding a signout's cash. Employee pages say "you". |
| Vendor | `recipient` on a direct expense, `vendor` | |
| Addendum | `addenda` | Additional cash or a cash return on a signout; an additional payment or vendor refund on a completed direct expense. |
| Vendor refund | `addenda.kind='return'` on a direct expense | A negative expense movement linked to the earlier payment it reverses; "Reembolso del proveedor" in Spanish. |
| Currency exchange | `exchange` | |
| Bank withdrawal | `bank_withdrawal`, `withdrawal` | |
| Donation | `donation` | |
| Starting cash | `opening` | |
| Adjustment | `adjustment`, `correction` | Includes safe-count corrections. |
| Expense report | `/FY##-NNNN`, `expense_report_drafts` | A signout's rows, shared by recipient and admin. |
| Add purchase | `POST /FY##-NNNN/api/rows` | Starts an expense row. In a purchase log, adds a purchase to the same row. |
| Cash actions | `POST /api/addenda/prepare` | Administrators record additional cash or a return on an open signout. |
| Row | draft row (`kind`), `entries` | The report shows purchases and missing cash alongside posted movements and calculated settlement papers. |
| Receipt | `expense` row; `receipts` once approved | Older reports stored these as `claim`s in `package`s. |
| Receipt number | `receipt_id` (`FY27-0042-R1`) | Numbers each receipt on a voucher. An expense report row gets it when first saved; a direct expense's receipts get theirs when filed and carry no amount. |
| No-receipt statement | `statement` document, `document_kind` | Signed in a receipt's place when there is none; named `FY27-0042-R3x`. Required to approve a row without a receipt. |
| Purchase log | `log` document, `purchase_log` doc type | One per signout: sheets listing purchases without receipts, filed as one PDF on one row; named `FY27-0042-log`. |
| Count sheet | `physical_count` document; `Safe count` adjustments | The signed record of one safe count, named `Txn-123` after the count's first transaction. |
| Split receipt / Split payment | `splits` | Split a receipt in an expense report or a payment in Review into parts with their own amounts and codes: one movement, several ledger lines. |
| Receipt total | `receipt_total` | Only for rows whose USD and MXN have opposite signs. |
| Submitted | `submitted` | Sent for approval; locked for the recipient. |
| Approved | `approved` | Posted to the ledger. |
| Settlement | `closeout` | Confirming the cash returned or reimbursed. Done by the administrator as part of approving the expense report. |
| Missing cash | `discrepancy` row | Cash the recipient lost. Entered only when the totals do not add up, with an explanation and a signed statement; the administrator acknowledges it at approval, and it posts as an adjustment into `RECONCILIATION`. Not for extra cash. |
| Account code | `expense_account` | "Category" in the bookkeeper report. |
| Class code | `class_code` | "Class" in the bookkeeper report. |
| Receipt value | `face_usd`, `receipt_face_*` | The purchase total on a receipt (the ledger's term). |
| USD value | basis, `basis_usd` | The recorded USD value of MXN held. |
| Calculated USD | `calc_usd` | "Calc USD" in exports. |
| Document inbox | `GET /api/documents/inbox` | Available scans. A draft can reserve a scan before filing it; a QR suggestion alone does not reserve it. |
| Return to inbox | `return_to_inbox` on a row PATCH | An administrator releases an unapproved scan for reassignment. The row and its receipt number stay on the report. |
| Capture | `/capture` | Turning photos and files into inbox documents. |
| Void / Replaced | `void` / `superseded` | |

Status labels live in `cash/static/js/common.js` (`cashLabels`).

## Spanish

Spanish text lives in `cash/static/js/i18n.js`. Wherever Spanish is used, use
Mexican Spanish, not a neutral or Castilian variant, and pick the Mexican word
whenever there is a choice. Keep a professional tone: address the reader as
*usted*, and keep slang and jokes out of the interface.

- Prefer the Mexican term: *celular* (not *móvil*), *computadora* (not
  *ordenador*), *vale* for a voucher, *subir* / *descargar* for files,
  *monto* (not *importe*) for an amount, *reporte* (not *informe*) for a
  report, *cambio de moneda* (not *cambio de divisas*), *capture* for
  entering data, *intente* (not *inténtelo*), *cierre* for a settlement
  (not *liquidación*, which also means severance pay), and *entrega de
  efectivo* for a signout.
- Numbers follow the app's format, which is also the Mexican one: a comma
  groups thousands and a period marks decimals (`MXN 1,234.50`).

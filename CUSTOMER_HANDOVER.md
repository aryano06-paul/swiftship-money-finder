# SwiftShip Logistics — Customer Handover

**Prepared for:** VP of Operations  
**Prepared by:** Aryan Paul  
**Reporting period:** December 2026 (sample data as at 30 December 2026, 12:00 UTC)

## 1. Executive Summary and Diagnosis

### What problems does SwiftShip face?

- Lack of coordination between order management, carrier tracking and billing systems.
- Employees manually compare records, making it time-consuming to identify late deliveries, incorrect invoices and shipment discrepancies.
- Estimated monthly losses of $18,000.

### What does my solution deliver?

- Connects all three data sources into a centralised system.
- Identifies $6,644.70 in financial exposure from December's sample records, approximately 37% of the estimated monthly loss.
- Detects 42 exceptions and nine records requiring correction.
- Provides an accessible dashboard explaining the financial consequences and supporting evidence for each problem.

Late deliveries account for $3,691.60, approximately 55.6% of the total identified exposure.

| Source of exposure | Amount |
|---|---:|
| Late deliveries | $3,691.60 |
| Billing overcharges | $875.10 |
| Stalled shipments | $1,065.00 |
| Unmatched records and contradictions | $1,013.00 |
| **Total** | **$6,644.70** |

Northline requires immediate attention because 8 of its 19 orders were late.

Its total financial exposure is $4,382.90. However, further investigation is needed before attributing every delay directly to Northline.

## 2. Monthly Savings Opportunity

| Category | Amount |
|---|---:|
| Estimated penalties already incurred | $3,691.60 |
| Potentially recoverable charges | $1,458.10 |
| Potentially preventable losses | $1,495.00 |
| **Total exposure** | **$6,644.70** |

The immediate opportunity for recovery and prevention is $2,953.10.

This does not represent guaranteed savings. Actual recoveries depend on validating invoices, carrier agreements and shipment records. Previously incurred penalties indicate where similar losses could be prevented in future months.

### Three recommended actions

| Priority | Action | Associated exposure | Responsible team |
|---|---|---:|---|
| 1 | Review Enterprise shipment allocation to Northline and consider alternative carriers | $3,055.00 | Operations Manager |
| 2 | Contact Metro Cargo to investigate its stalled Enterprise shipment | $422.00 | Carrier Relations Team |
| 3 | Investigate Quickhaul's late Enterprise delivery and establish corrective measures | $396.00 | Operations Manager |

These amounts represent historical or current exposure associated with each action, rather than guaranteed savings.

## 3. Day 1 and the Next 30 Days

| Period | Action plan |
|---|---|
| Day 1 | Use the dashboard, review high-value exceptions, prepare carrier disputes and investigate the nine quarantined records using the available sample data. |
| Week 1 | Work with operations and finance teams to verify carrier rates, delivery commitments, penalty and refund policies. Establish baseline performance and manual reconciliation time. |
| Week 2 | Obtain ERP exports, carrier tracking feeds and billing records with assistance from SwiftShip's IT team. Establish secure access and validate incoming data. |
| Week 3 | Introduce scheduled data processing, shipment notifications and escalation procedures. Train employees to investigate and resolve exceptions. |
| Week 4 | Compare financial recoveries, delivery performance and manual reconciliation time against established baselines. Present findings to the VP of Operations. |

The current solution supports file-based processing. Scheduled processing, live connections and notifications are proposed next steps.

## 4. Operational Runbook

### A. When a carrier feed is unavailable

1. Check the last successful tracking update and identify the affected carrier.
2. Notify the Operations Manager, SwiftShip's IT department and the carrier representative.
3. Identify affected shipments, prioritising Enterprise and time-sensitive deliveries.
4. Treat tracking information as temporarily unreliable; do not assume shipments have failed.
5. Request manual shipment updates while the feed is unavailable.
6. Escalate unresolved outages to the IT lead and Operations Manager after two hours, as a proposed operating policy.
7. Reprocess missing tracking records through the existing pipeline once the feed is restored. Confirm that no duplicates were created and review updated exceptions.

### B. When quarantined records accumulate

1. Examine the **Records to fix** section at the start and end of each working day.
2. Review the rejection reason and the original source record.
3. Contact the responsible ERP, carrier or billing representative to confirm the correct information. Never guess missing details.
4. Amend the record and replay it using the dashboard.
5. Confirm successful processing and review any resulting changes to financial totals and exceptions.
6. Escalate records that cannot be corrected within one working day to the Operations Manager.

## 5. 30-Day Success Metrics

| KPI | Current baseline | Proposed 30-day target |
|---|---|---|
| Overall SLA breach rate | 13 of 56 non-cancelled orders (23%) | 16% or lower |
| Northline late-order rate | 8 of 19 orders (42%) | Below 30% |
| Recovery of confirmed eligible charges | Not yet measured | At least 80% |
| Original quarantine backlog | 9 records | 0 unresolved |
| Stalled shipment investigation | Not yet measured | Within 24 hours |
| Manual reconciliation time | Establish in Week 1 | Reduce by at least 50% |

The targets are proposed, not achieved outcomes. Compare late-order rates using the same definition.

**Who should track these KPIs?**

- Operations team: delivery performance and stalled shipments.
- Finance team: disputed charges and actual money recovered.
- IT and operations teams: quarantined records and processing reliability.
- VP of Operations: overall progress during weekly reviews.

## 6. Assumptions and Limitations

- Synthetic shipment information from December 2026 is used for this analysis.
- Carrier names, contracted rates and currency exchange rates are illustrative.
- $4,756.60 of the identified financial exposure depends on assumed penalty and risk rates. SwiftShip should validate these against its carrier and customer contracts.
- Labour costs associated with spreadsheet work have not been quantified.
- The application currently processes data files; live connectivity to operational systems requires SwiftShip's IT team to provide appropriate access and data.

## Conclusion

SwiftShip now has a clearer view of where it is losing money. The immediate priority is investigating recoverable charges and preventing further shipment-related costs. Over the next 30 days, SwiftShip should validate its financial assumptions, connect its data sources and measure actual recoveries.

Regards,  
Aryan Paul

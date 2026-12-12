# SEC XBRL Tag Fallback Map

- Primary US-GAAP revenue tags (in precedence order):
  1. `RevenueFromContractWithCustomerExcludingAssessedTax`
  2. `RevenueFromContractWithCustomerIncludingAssessedTax`
  3. `Revenues`
  4. `SalesRevenueNet`
- Foreign Private Issuers (Form 20-F): `ifrs-full:Revenue`.
- Standalone Quarter Duration Filter: `75 <= (end - start).days <= 105`.
- Q4 Flow Formula: `Q4 = FY_10K_flow - NineM_Q3_10Q_flow`.

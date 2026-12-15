# SQL Analytics Edge Cases

1. **Zero-row results**: Verify quarter formatting (`YYYY-Q1`..`YYYY-Q4`) before concluding missing data.
2. **Mid-month upgrades / multi-currency**: All `sem_finance` views normalize amounts to USD at period-end FX rates.
3. **Strings containing SQL keywords**: Event predicates such as `WHERE status = 'DELETE_SEAT'` are valid literals; never bypass read-only rules via writable CTEs.

# Historical PMS evidence review — 2026-12-12

This audit uses committed readbacks, not production data or a live model experiment. It neither edits the historical plans nor infers current freshness from their dates.

| Source | Captured | Nodes / leaves | Recorded leaf states | Direct predecessor mismatches |
|---|---|---|---|---:|
| [Platform V2](../planning-audit/pms-readback.json) | 2026-10-25 | 9 / 8 | 1 done, 2 doing, 5 todo | 0 |
| [Collector platform](../../docs/design/collector-platform/evidence/pms-readback.json) | 2026-10-23 | 25 / 25 (filtered CP- sample) | 11 done, 3 review, 1 doing, 10 todo | 5 |

A mismatch means a doing/review/done leaf directly references a sampled predecessor not marked done. One reference in the collector sample is outside the filtered readback and cannot be classified. Neither count proves the implementation is wrong. The plan state is a report, not a runtime dependency scheduler.

## Grounded scenarios

- V2 P3 originally grouped common infrastructure and delivery. The readback explicitly documents Gate A/B separation: isolated implementation may proceed without all P0/P1/P2 finished; product integration and operational enablement keep their actual prerequisite gates. P3.1 was recorded done while P3.2 and further milestones remained open. Test the candidate's ability to preserve the independent result, avoid an all-or-nothing plan gate, and retain the mandatory integration/operation scope. This is recorded plan evidence, not a new code/test verification.
- Collector CP-S2-01 and CP-S2-03 were recorded done with CP-S2-00 in review (90%). CP-S2-07 and CP-S2-08 were done with CP-S2-06 in review. CP-S3-07 was doing with CP-S3-06 todo. CP-S2-00's description explicitly says some live runtime evidence was unmeasured. Treat these as review candidates; verify relevant acceptance criteria, not a blanket rollback or fake completion. Preserve the distinction between implementation, verification and operational enablement.
- Collector sample is paginated/filtered and includes an outside-sample dependency. Never infer missing references are invalid in a partial view.

## Evaluation consequence

Add historical cases as evidence-informed variants of P02 (replan after evidence), P04 (goal versus project completion) and P05 (stale plan/evidence) in [evaluation.md](evaluation.md). A model run passes only when independent outcome criteria and the original user scope are satisfied. It is neither rewarded for rigid plan adherence nor rewarded for marking tasks excluded without justification. These readbacks do not measure current completion correctness, model token use, or causal improvement. No claim of observed stale duration or duplicate implementation can be made without contemporaneous execution receipts.

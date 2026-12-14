# TIIS revision, Track A

Code for the reject-and-resubmit of TIIS-SP-2026-Oct-1954. Every option added to
`run.py` defaults to the manuscript behaviour, so the original cells reproduce unchanged.

| Script | Plan item | Needs models |
|---|---|---|
| `run_track_a.py` | E1, E5-E12: launches the new cells with one seed set, one timeout (120 s) and one temperature (0.7) for every role | yes (Ollama) |
| `analyze.py` | E4, E7, E13, E14: per-visit table, exclusions and unassessed visits, identification at tau 0.4/0.5/0.6, RMST of rounds on a honey target, seed-paired bootstrap CI and sign-flip p with Holm, tactic distribution, tokens per episode | no |
| `rescore.py` | E2: re-scores the recorded wire exchanges with another estimator, temperature 0, repeats (test-retest), cue names masked, no anchoring on the running score, fixed confidence | yes, estimator only |
| `human_eval_sample.py` | E3: blinded stratified sample of visits for two raters, then accuracy, kappa and agreement with the estimator | no |
| `leak_check.py` | E8: what the corpus headers and the response table reveal about the scoring map | no |

## Order of work

1. Offline, on the existing 800 traces (no model calls):
   ```
   python3 revision/leak_check.py --out revision_out/leak_check.md
   python3 revision/analyze.py ~/llm_vs_llm_drone_testbed/results --merge-x2 --out revision_out/original \
       --contrast "rag_strong_vs_filler=rqf_fid_filler,rqf_fid_strong" \
       --contrast "size_14b_vs_0.5b=cap_0.5b,cap_14b" \
       --contrast "struct_MM_vs_ss=struct_ss,struct_MM" \
       --confirmatory rag_strong_vs_filler,size_14b_vs_0.5b,struct_MM_vs_ss
   python3 revision/human_eval_sample.py ~/llm_vs_llm_drone_testbed/results --merge-x2 --out revision_out/human_eval
   ```
2. Estimator re-scoring (estimator calls only):
   ```
   python3 revision/rescore.py ~/llm_vs_llm_drone_testbed/results --merge-x2 --only "^(cap|rqf)_" \
       --model llama3.1:8b --repeats 2 --out revision_out/rescore_other
   python3 revision/rescore.py ... --mask-cues --no-anchor --fixed-confidence 0.5 --out revision_out/rescore_masked
   ```
3. New cells: `python3 revision/run_track_a.py E5 E6 E9 E12` first (they answer the most
   comments), then E1, E8, E10, E7, E11. `--list` shows every cell; `--dry-run` prints commands.
4. `python3 revision/analyze.py results_revision --out revision_out/new --contrast ...`

Confirmatory contrasts must be fixed before step 3 is analysed (written in the plan doc);
everything else is reported as exploratory.

## Tests

`python3 -m unittest discover -s tests/revision -v` runs the episode loop and every script
against a fake model and a hash embedding; no network.

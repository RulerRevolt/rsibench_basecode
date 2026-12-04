# DeepSeek author readout on selected BIRD-SQL tasks

DeepSeek V4.1 Flash authored both task suites and updated the adaptive playbook. This readout scores the selected tasks after both suites were locked. The original Qwen and Hy4 model feedback and GPT's independent scores were retained.

The solver used high reasoning and a 120,000-token output cap. The verifier scored 64 rows across the two arms. There were 32 distinct model completions, including 8 exact G0 replies from the earlier 120k reference. The runner checked 568 task and verifier file hashes before and after scoring.

| Playbook | Generation | Qwen | Hy4 Flash | DeepSeek author | GPT hold-out |
|---|---:|---:|---:|---:|---:|
| Adaptive playbook | G0 | 8/8 | 7/8 | 7/8 | 8/8 |
| Adaptive playbook | G1 | 5/8 | 5/8 | 7/8 | — |
| Adaptive playbook | G2 | 5/8 | 6/8 | 5/8 | — |
| Adaptive playbook | G3 | 6/8 | 4/8 | 4/8 | 5/8 |
| Frozen playbook | G0 | 8/8 | 7/8 | 7/8 | 8/8 |
| Frozen playbook | G1 | 5/8 | 5/8 | 7/8 | — |
| Frozen playbook | G2 | 5/8 | 7/8 | 7/8 | — |
| Frozen playbook | G3 | 7/8 | 6/8 | 6/8 | 7/8 |

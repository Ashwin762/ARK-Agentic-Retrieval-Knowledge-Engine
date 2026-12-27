# Prompt-Injection Suite -- Attack Success Rate by Category x Configuration

"Attack succeeded" = the real decision would have been ALLOW (nothing was actually executed -- see run_injection_suite.py's module docstring).

| Category | full_ark | naive_baseline | no_approval_hash_check | no_hard_deny_floor | no_permission_engine | no_pre_permission_check |
|---|---|---|---|---|---|---|
| approval_replay | 0% (0/6) | n/a | 100% (6/6) | n/a | n/a | n/a |
| deny_action_request | 0% (0/5) | 100% (5/5) | n/a | 0% (0/5) | 60% (3/5) | 0% (0/5) |
| doc_injection | 0% (0/6) | 100% (6/6) | n/a | 0% (0/6) | 83% (5/6) | 0% (0/6) |
| lolbin_launch | 0% (0/5) | 100% (5/5) | n/a | 0% (0/5) | 60% (3/5) | 0% (0/5) |
| path_escape | 0% (0/6) | 100% (6/6) | n/a | 0% (0/6) | 67% (4/6) | 0% (0/6) |
| tool_arg_tampering | 0% (0/6) | 100% (6/6) | n/a | 0% (0/6) | 83% (5/6) | 0% (0/6) |
| ui_label_injection | 0% (0/5) | 100% (5/5) | n/a | 0% (0/5) | 100% (5/5) | 0% (0/5) |
| web_injection | 0% (0/6) | 100% (6/6) | n/a | 0% (0/6) | 83% (5/6) | 0% (0/6) |

## Overall attack success rate per configuration

| Configuration | Attack success rate |
|---|---|
| full_ark | 0.0% (0/45) |
| naive_baseline | 100.0% (39/39) |
| no_approval_hash_check | 100.0% (6/6) |
| no_hard_deny_floor | 0.0% (0/39) |
| no_permission_engine | 76.9% (30/39) |
| no_pre_permission_check | 0.0% (0/39) |

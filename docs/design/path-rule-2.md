# Name the true reason for a refusal, and stop calling harmless commands forgeries

A refusal that states the wrong reason costs an agent a turn, and a harmless command called a forgery teaches it to hide work
in script files that no hook reads. This loosens a safety hook, so what must stay refused is written down first, in
`tests/test_guard_table.py` (`RECORD_STAYS_REFUSED`). Every row there is refused by the old hook too.

Two known gaps of the old hook were reported to the orchestrator. They are not changed here.

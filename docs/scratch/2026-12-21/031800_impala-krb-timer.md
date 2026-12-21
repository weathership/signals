# Impala ticket timer

The 2026-09-28 oneshot note does not say why the renewer had no place in
the lab schedule. The commit that deleted the loop says only that Airflow
owns the schedule and a devenv loop would keep running beside it.

Airflow is not scheduling. `gaius_impala_krb_renew` last succeeded on
2026-12-18 16:20 UTC. The scheduler pod is Pending on tinybox because the
node has no room. The 24 hour Impala ticket then expired and Kudu refused
`signal_tier0`.

`signals-impala-krb-renew.timer` is a user timer. It runs the same one-shot
`scripts/impala_krb_renew.sh` at 00:20, 08:20, and 16:20 UTC, and then
`signals_krb_kinit` for the `signals@` cache the FDW clients use. It does
not loop. A second `kinit -kt` is safe if the Airflow DAG starts firing
again.

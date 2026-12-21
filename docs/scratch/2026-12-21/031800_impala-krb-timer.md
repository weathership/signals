# Impala ticket timer

The 2026-09-28 oneshot note records why the renewer has no place in the
lab schedule: Airflow is the consolidated view. A resident loop is a
second clock beside the DAGs an operator can see. The commit that
deleted the loop says the same thing more briefly: Airflow owns the
schedule, and a devenv loop would keep running beside it.

Airflow is not scheduling. `gaius_impala_krb_renew` last succeeded on
2026-12-18 16:20 UTC. The scheduler pod is Pending on tinybox because the
node has no room. The 24 hour Impala ticket then expired and Kudu refused
`signal_tier0`.

`signals-impala-krb-renew.timer` was enabled while the scheduler could
not be placed. It ran the same one-shot, then `signals_krb_kinit`. Once
`DiskPressure` cleared and `gaius_impala_krb_renew` caught up, that user
timer and `gaius-disk-reclaim.timer` were disabled. Airflow is the only
clock.

# Hub Iroh is a stack process

The ad-hoc listener on `100.96.0.4:55592` was stopped. `signals-iroh.service`
spawned the replacement. It is pinned to the opslab endpoint id from the
last Announce. Any other remote id is closed before a stream is read.

Live state: `/run/user/1001/signals-iroh.state`

```
endpoint_id=cf7cfe0ad8037178038ed8a17c0b8c04c199573b9bed58d519c250f0735eb99a
bind=100.96.0.4:55592
```

`devenv up` starts `processes.signals-iroh`. The unit is the membership
hook and the fallback when that daemon predates the process. The secret
and the pin stay in `~/.config/signals/iroh.env`.

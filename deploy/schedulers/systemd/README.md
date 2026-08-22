# systemd user timer contract

Linux installation is deferred until the platform gate is approved. The future
unit must invoke the same `run-tick --config <path>` argv as the macOS launcher,
use a user timer, and leave cursor, outbox, lock, and scheduler state to the
collector runtime.

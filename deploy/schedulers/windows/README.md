# Windows Task Scheduler contract

Windows installation is deferred until the platform gate is approved. The
future task must invoke the same `run-tick --config <path>` argv as the macOS
launcher and must not implement a second cursor, outbox, or lock protocol.

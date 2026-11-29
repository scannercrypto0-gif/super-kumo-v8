# Operational 019 WS diagnostics

This main-targeted port of #321 carries the read-only installed import parity
and child-failure evidence reader, plus the bounded PowerShell capture and
evidence writer. The original #321 retains the service, collector, recovery
operator and their integration tests on its pinned legacy base.

The Python API checks the installed tree and manifest passed by its caller.
It resolves the pinned legacy import closure and checks the production
entrypoint with `--help` only after verifying the origins and pins. The
PowerShell module accepts an explicit executable and argument list for
capture, and explicit segment and cycle paths for writing evidence.
The owning supervisor remains responsible for launch authorization, runtime
pin validation, custody, and HOLD. Importing the module does not run a child
or write state.

The offline checks use generated processes and temporary files. The workflow
exercises PowerShell 7 on Ubuntu and Windows and Windows PowerShell 5.1.
The installed legacy service and any change to its integration remain
subject to their existing approval and deployment controls.

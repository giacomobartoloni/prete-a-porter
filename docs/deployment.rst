===========
Deployment
===========

The `README <../README.md>`_ and checked-in Compose files are the supported
setup reference. Use Python 3.12+ and uv for host development or the Compose
stack for local container development. Separate specialist services are
required; the orchestrator does not spawn stdio subprocesses.

Development and verification
============================

Follow the `fixture-backed all-host workflow <../contracts/README.md>`_ for
deterministic verification without external provider calls. Use matching complete
Basic Auth credentials and exact advertised agent URLs.

Production
==========

Do not deploy the migration branch until coordinated release gates pass.
A2A 1.0 requires encrypted production communication. Public ingress Caddy TLS
does not protect internal HTTP A2A traffic; use verified HTTPS for both agent
endpoints. Use the `TLS Compose overlay <../deploy/a2a-tls/README.md>`_ with
operator-provisioned certificates. See `ADR-011 <adr/0011-official-a2a-sdk.md>`_ for the migration,
security gate and rollback. Roll back the supervisor (including the in-process
native UI) and both specialists together, not individually.

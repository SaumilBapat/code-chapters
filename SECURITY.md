# Security

Report a suspected vulnerability privately through GitHub's **Report a vulnerability** feature if it is available, or contact the repository owner's public security contact. Do not post credentials, private source or guest data in an issue. A reproducible report should identify the affected commit, entry point, trust boundary and observed impact.

Important boundaries include anonymous public-source acquisition, archive/path containment, source identity and hashes, native HTTP parsing, publication locking and rollback, model-output validation, guest comment ownership, CSRF and resource bounds.

This is early software. Passing tests is not a security certification. Keep the state directory and credentials private, deploy an external origin over HTTPS, and apply capacity and abuse controls appropriate to your host. The current release is the supported code line; there is no promised backport schedule.

# SmaugBox instructions

SmaugBox is the public PostgreSQL and pgvector packaging component of MythMail. Read the README and any available integration requirements before changing the build. Preserve this repository's independent history and update the integration gitlink after verifying compatibility.

Keep this repository self-contained for public COPR builds. Use synthetic vectors in disposable PostgreSQL instances. Keep private data, credentials, and deployment configuration out of the sources and build logs. Obtain explicit authorization before changing a production host.

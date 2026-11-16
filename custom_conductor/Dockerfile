# Builds a local iotronic-conductor image = the original lucadagati image
# + the Customizable Monitoring (metrics) API patch applied on top,
# including the SSN/SOSA-aligned metric definitions and the cross-board
# metric-definitions lookup.
#
# The base image ships with *multiple* physical copies of the `iotronic`
# package (a source checkout under /opt/build/iotronic AND a pip-installed
# copy under .../dist-packages) -- and the pip-installed one is the copy
# actually used by the installed console scripts (iotronic-dbsync, the API
# server), NOT necessarily the one a plain `python3 -c "import iotronic"`
# resolves to from an arbitrary cwd. So: find every real copy on disk and
# overlay the whole patch tree onto each of them.

FROM lucadagati/iotronic-conductor:latest

COPY patched_files_iotronic /tmp/iotronic_patch

# The API runs under Apache as user `iotronic`, not root. `cp -a` below keeps
# the permissions the files have on the host, and an editor or tool that saves
# a file as 0600 makes it unreadable to the API: every request then fails
# with 500 (PermissionError on import). Normalise before copying.
RUN chmod -R a+rX /tmp/iotronic_patch

RUN set -eux; \
    PKG_DIRS=$(find / -xdev -type d -name iotronic 2>/dev/null); \
    echo "Candidate iotronic dirs found:"; \
    echo "$PKG_DIRS"; \
    if [ -z "$PKG_DIRS" ]; then echo "ERROR: no iotronic package dir found"; exit 1; fi; \
    PATCHED=0; \
    for PKG in $PKG_DIRS; do \
        if [ -f "$PKG/db/sqlalchemy/models.py" ]; then \
            echo ">>> Patching $PKG"; \
            cp -a /tmp/iotronic_patch/. "$PKG/"; \
            find "$PKG" -name "__pycache__" -exec rm -rf {} + ; \
            PATCHED=$((PATCHED+1)); \
        else \
            echo ">>> Skipping $PKG (doesn't look like a full iotronic package)"; \
        fi; \
    done; \
    rm -rf /tmp/iotronic_patch; \
    echo "Patched $PATCHED copies of the iotronic package."; \
    if [ "$PATCHED" -eq 0 ]; then exit 1; fi

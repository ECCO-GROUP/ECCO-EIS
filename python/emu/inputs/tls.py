"""Certificate (CA) lists for HTTPS connections to ECCO Drive.

Some Pythons check server certificates against their own CA list rather
than the operating system's. At NAS, for example, the pkgsrc Python on
the front ends uses a 2022 list under /nasa/pkgsrc/... that can't verify
ecco.jpl.nasa.gov, while the system list (/etc/pki/tls/certs/
ca-bundle.crt, the one wget uses) can. So when the default list fails
the certificate check, emu tries the system lists in turn. Certificate
checking is never turned off.
"""

import os
import ssl
import urllib.error
import urllib.request

# The operating system's CA lists: RHEL/TOSS/CentOS/Fedora, then
# Debian/Ubuntu, then SUSE
SYSTEM_CA_FILES = [
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/ssl/ca-bundle.pem",
]

# Environment variables through which the user chooses the CA list
CA_ENV_VARS = ("SSL_CERT_FILE", "SSL_CERT_DIR")


def is_cert_error(error):
    """True if error (from opening a URL) is a failed certificate check."""
    reason = getattr(error, "reason", error)
    return isinstance(reason, ssl.SSLCertVerificationError)


def candidate_openers(ca_files=None, environ=None):
    """Yield (ca_file, opener) pairs to try in order: first urllib's
    default (ca_file None), then one per existing system CA file. If the
    user set SSL_CERT_FILE or SSL_CERT_DIR, only the default is tried, so
    their choice is respected.
    """
    ca_files = SYSTEM_CA_FILES if ca_files is None else ca_files
    environ = os.environ if environ is None else environ

    # The default: Python's own CA list, or the user's SSL_CERT_FILE/DIR
    yield None, urllib.request.build_opener()
    if any(environ.get(name) for name in CA_ENV_VARS):
        return

    # Then each system CA list that exists and loads (an unreadable or
    # malformed one is skipped), with full certificate checking
    for ca_file in ca_files:
        if not os.path.isfile(ca_file):
            continue
        try:
            context = ssl.create_default_context(cafile=ca_file)
        except (OSError, ssl.SSLError):
            continue
        yield ca_file, urllib.request.build_opener(urllib.request.HTTPSHandler(context=context))


def cert_help(url, tried, environ=None):
    """The message for a certificate check that failed with every CA
    list tried (tried: the system CA files used, besides the default).
    """
    environ = os.environ if environ is None else environ
    chosen = [f"{name}={environ[name]}" for name in CA_ENV_VARS if environ.get(name)]
    if chosen:
        return (f"The certificate of {url} could not be verified with {', '.join(chosen)}. "
                "Check that setting, or unset it to let emu try the system CA lists.")
    lists = ", ".join(tried) if tried else "none found"
    return (f"The certificate of {url} could not be verified with Python's CA list "
            f"or the system ones ({lists}). Set SSL_CERT_FILE to a CA file that "
            "verifies it (ask your system administrators which).")

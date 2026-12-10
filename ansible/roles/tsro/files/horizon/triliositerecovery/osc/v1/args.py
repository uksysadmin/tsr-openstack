"""Argument values are stripped before they leave the client.

A site was registered by pasting its Keystone URL and the value stored with
a leading space. auth_url is how the peer cluster recognises that site, the
comparison is exact, and a leading space renders as nothing in any listing
-- so every cross-site sync failed with "Site <uuid> not found" naming an
id from the other cluster's database, and it took four days.

The server strips incoming values now, so this is not what makes the value
correct. It is what makes the command honest: without it the client sends
one thing, the server stores another, and anything the client echoes back
-- a confirmation, an error quoting the value -- shows the untrimmed
original. Someone comparing that against the stored value sees two strings
that look identical and one that works.

Applied through the parser rather than argument by argument. Forty-one
parsers with several hundred arguments between them is not a list anyone
keeps correct, and the one that gets forgotten is the one that matters.

Secrets are left alone. A password may legitimately begin or end with a
space, and trimming one turns a correct credential into a failed login.
"""
import re

# Matched against the option strings and the dest. Broad on purpose: a
# false positive leaves a value untrimmed, a false negative corrupts a
# credential.
SECRET = re.compile(r'password|passwd|secret|token|_pass$|^pass$', re.I)

# Actions that consume a value argparse would pass through `type`. Setting
# `type` on any other action is a TypeError at parser construction.
VALUE_ACTIONS = (None, 'store', 'append')


def stripped(value):
    """An argparse `type` that trims surrounding whitespace."""
    return value.strip() if isinstance(value, str) else value


def strip_parser(parser):
    """Strip the value of every argument added to `parser` after this.

    Returns the parser, so it drops into the usual idiom:

        parser = args.strip_parser(super().get_parser(prog_name))

    An argument that declares its own `type` keeps it -- the caller has
    said what the value is, and second-guessing that would break `int`.
    With `nargs`, argparse applies `type` per item, so a list is stripped
    element by element.
    """
    original = parser.add_argument

    def add_argument(*names, **kwargs):
        secret = (any(SECRET.search(n) for n in names)
                  or SECRET.search(kwargs.get('dest') or ''))
        if ('type' not in kwargs
                and kwargs.get('action') in VALUE_ACTIONS
                and not secret):
            kwargs['type'] = stripped
        return original(*names, **kwargs)

    parser.add_argument = add_argument
    return parser

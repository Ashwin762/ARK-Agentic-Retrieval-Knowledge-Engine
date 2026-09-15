"""
Sample script for ARK's analyze_codebase tool demo/tests.

Deliberately contains a few well-known, easy-to-spot security
anti-patterns (hardcoded secret, string-concatenated SQL, eval() on
untrusted input) so a real "identify security risks" analysis has
genuine, concrete substance to find. Not real ARK code -- lives in the
sandbox purely as analysis fodder.
"""
import os

API_KEY = "sk-hardcoded-secret-12345"


def run_query(user_input):
    query = "SELECT * FROM users WHERE name = '" + user_input + "'"
    return query


def load_config():
    return eval(os.environ.get("CONFIG", "{}"))

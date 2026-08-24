"""
Tests supervisor.py's error-comparison logic used by the "two identical
failures triggers the simplest-fallback prompt" mechanism:
_extract_error_line_info() and _error_signature(). Both are pure string
functions — no LLM calls, no subprocess execution.
"""

from app.supervisor import _error_signature, _extract_error_line_info


TRACEBACK_NAME_ERROR = """Traceback (most recent call last):
  File "script.py", line 8, in <module>
    print(undefined_variable)
NameError: name 'undefined_variable' is not defined
"""

TRACEBACK_NAME_ERROR_REPEATED = """Traceback (most recent call last):
  File "script.py", line 8, in <module>
    print(undefined_variable)
NameError: name 'undefined_variable' is not defined
"""

TRACEBACK_VALUE_ERROR = """Traceback (most recent call last):
  File "script.py", line 3, in <module>
    raise ValueError('boom')
ValueError: boom
"""

# Reconstructs the real "unterminated string literal" failure mode hit earlier.
TRACEBACK_SYNTAX_ERROR = '''  File "script.py", line 12
    text = f"""Summary
                ^
SyntaxError: unterminated triple-quoted string literal (detected at line 15)
'''

TRACEBACK_SYNTAX_ERROR_DIFFERENT_LINE = '''  File "script.py", line 40
    header = f"""Report Header
                 ^
SyntaxError: unterminated triple-quoted string literal (detected at line 43)
'''


def test_extract_error_line_info_pulls_line_number_and_source():
    assert _extract_error_line_info(TRACEBACK_NAME_ERROR) == "Line 8: print(undefined_variable)"


def test_extract_error_line_info_handles_syntax_error_with_caret_line():
    assert _extract_error_line_info(TRACEBACK_SYNTAX_ERROR) == 'Line 12: text = f"""Summary'


def test_extract_error_line_info_returns_empty_string_with_no_traceback():
    assert _extract_error_line_info("some random text, not a traceback at all") == ""


def test_error_signature_matches_for_two_identical_tracebacks():
    """The exact scenario the fallback mechanism watches for: attempt N and N+1 fail identically."""
    assert _error_signature(TRACEBACK_NAME_ERROR) == _error_signature(TRACEBACK_NAME_ERROR_REPEATED)


def test_error_signature_matches_for_identical_syntax_errors():
    assert _error_signature(TRACEBACK_SYNTAX_ERROR) == _error_signature(TRACEBACK_SYNTAX_ERROR)


def test_error_signature_differs_for_different_exception_types():
    assert _error_signature(TRACEBACK_NAME_ERROR) != _error_signature(TRACEBACK_VALUE_ERROR)


def test_error_signature_differs_for_same_exception_type_different_line():
    """Same SyntaxError message shape, but a genuinely different failing line -> must not be treated as a repeat."""
    assert _error_signature(TRACEBACK_SYNTAX_ERROR) != _error_signature(TRACEBACK_SYNTAX_ERROR_DIFFERENT_LINE)


def test_error_signature_drives_the_two_strikes_fallback_decision():
    """
    Mirrors supervisor.py's actual check:
    `len(error_history) >= 2 and _error_signature(error_history[-1]) == _error_signature(error_history[-2])`
    """
    repeated_history = [TRACEBACK_NAME_ERROR, TRACEBACK_NAME_ERROR_REPEATED]
    assert _error_signature(repeated_history[-1]) == _error_signature(repeated_history[-2])

    varied_history = [TRACEBACK_VALUE_ERROR, TRACEBACK_NAME_ERROR]
    assert _error_signature(varied_history[-1]) != _error_signature(varied_history[-2])

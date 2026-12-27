"""
Startup-time fix (P1.5): keep `transformers` + `torch` out of backend import.

langchain_core.language_models.base does `from transformers import
GPT2TokenizerFast` at import time, only to have a fallback tokenizer for
BaseLanguageModel.get_num_tokens(). With transformers installed (ARK needs
it for sentence-transformers), every backend start imported transformers
and torch: measured ~9 s warm and ~50 s cold of the backend's ~58 s import.
ARK never calls get_num_tokens.

defer_langchain_tokenizer_import() imports that one langchain module with
`transformers` hidden, then gives it a lazy GPT2TokenizerFast stand-in whose
from_pretrained() imports the real class on first use. Behaviour is
unchanged (token counting still works if anything ever asks); only the
import moves from startup to first use. transformers/torch are then loaded
when the embedding model is first needed (app.model_warmup does that in the
background after the server is up).

Must run before anything imports langchain_core; app/__init__.py calls it.
Never raises -- on any surprise it leaves langchain_core to import normally.
"""

import importlib.abc
import importlib.util
import sys


class _HideTransformers(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "transformers" or fullname.startswith("transformers."):
            raise ImportError("transformers deferred until first use (app.fast_startup)")
        return None


class _LazyGPT2TokenizerFast:
    """Stands in for transformers.GPT2TokenizerFast inside langchain_core."""

    @staticmethod
    def from_pretrained(*args, **kwargs):
        from transformers import GPT2TokenizerFast
        return GPT2TokenizerFast.from_pretrained(*args, **kwargs)


def defer_langchain_tokenizer_import() -> bool:
    """Returns True if the deferral is in place."""
    module_name = "langchain_core.language_models.base"
    if module_name in sys.modules or "transformers" in sys.modules:
        return False  # too late (or transformers already paid for): nothing to save
    try:
        if importlib.util.find_spec("langchain_core") is None:
            return False
        has_transformers = importlib.util.find_spec("transformers") is not None  # cheap: no import
    except Exception:
        return False
    blocker = _HideTransformers()
    sys.meta_path.insert(0, blocker)
    try:
        base = importlib.import_module(module_name)
    except Exception:
        return False
    finally:
        try:
            sys.meta_path.remove(blocker)
        except ValueError:
            pass
    if has_transformers:
        base._HAS_TRANSFORMERS = True
        base.GPT2TokenizerFast = _LazyGPT2TokenizerFast
    return True


def defer_openwakeword_training_import() -> bool:
    """openwakeword/__init__.py imports custom_verifier_model, which imports
    scikit-learn just to *train* custom verifier models -- measured 14.3 s on
    this machine, paid on every wake-word load although ARK never trains or
    uses a verifier. Registers a stand-in for that one module whose
    train_custom_verifier() imports the real module on first call, so
    behaviour is unchanged if anything ever does train one. Must run before
    openwakeword is imported. Returns True if the deferral is in place."""
    import types

    name = "openwakeword.custom_verifier_model"
    if name in sys.modules or "openwakeword" in sys.modules:
        return False

    def train_custom_verifier(*args, **kwargs):
        sys.modules.pop(name, None)
        real = importlib.import_module(name)
        return real.train_custom_verifier(*args, **kwargs)

    stub = types.ModuleType(name)
    stub.train_custom_verifier = train_custom_verifier
    stub.__ark_deferred__ = True
    sys.modules[name] = stub
    return True

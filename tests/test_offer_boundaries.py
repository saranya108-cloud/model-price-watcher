"""Gate 1b: static boundaries of the offers package (H, GB-1, GB-3)."""

import ast
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "model_price_watcher"
OFFERS = PACKAGE / "offers"
OFFERS_MODULES = {"__init__.py", "canonical.py", "values.py", "model.py", "identity.py", "temporal.py",
                  "registry.py", "interpret.py", "reduce.py"}
ALLOWED_STDLIB = {"dataclasses", "enum", "decimal", "datetime", "hashlib", "json", "typing", "__future__",
                  "types"}
SHIM = "model_price_watcher.providers.cheaper_inference"
ALLOWED_EXTERNAL = {"registry.py": {("model_price_watcher.acquisition", "OPENROUTER_CATALOG_URL"),
                                    (SHIM, "STREAM_ID"), (SHIM, "SOURCE_URL"),
                                    (SHIM, "V1_SOURCE_METADATA"), (SHIM, "SOURCE_METADATA")},
                    "interpret.py": {("model_price_watcher.detection", "SnapshotFrame"),
                                     ("model_price_watcher.models", "AdvertisedQuoteBasis"),
                                     ("model_price_watcher.models", "AdvertisedTokenQuote"),
                                     ("model_price_watcher.models", "SourceMetadata"),
                                     ("model_price_watcher.storage", "ObservationRecord"),
                                     ("model_price_watcher.storage", "SnapshotRecord")},
                    "reduce.py": {("model_price_watcher.detection", "SnapshotFrame"),
                                  ("model_price_watcher.models", "AdvertisedTokenQuote"),
                                  ("model_price_watcher.storage", "ObservationRecord"),
                                  ("model_price_watcher.storage", "SnapshotRecord")}}


def _trees():
    return {path.name: ast.parse(path.read_text(encoding="utf-8")) for path in sorted(OFFERS.glob("*.py"))}


def _imported_modules(tree):
    """Every imported module name; relative imports come back as '.' plus the module."""
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.append("." * node.level + (node.module or ""))
    return names


class OffersBoundaryTests(unittest.TestCase):
    def test_only_planned_modules_exist(self):
        self.assertEqual({p.name for p in OFFERS.glob("*.py")}, OFFERS_MODULES)
        self.assertEqual([p for p in OFFERS.iterdir() if p.is_dir() and p.name != "__pycache__"], [])

    def test_imports_are_stdlib_offers_or_listed_names(self):
        for name, tree in _trees().items():
            allowed = ALLOWED_EXTERNAL.get(name, set())
            imported_external = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        with self.subTest(module=name, imports=alias.name):
                            self.assertIn(alias.name.split(".")[0], ALLOWED_STDLIB, alias.name)
                elif isinstance(node, ast.ImportFrom):
                    module = node.module or ""
                    if (node.level
                            or module.split(".")[0] in ALLOWED_STDLIB
                            or module == "model_price_watcher.offers"
                            or module.startswith("model_price_watcher.offers.")):
                        continue
                    pairs = {(module, alias.name) for alias in node.names}
                    imported_external |= pairs
                    with self.subTest(module=name, imports=module):
                        self.assertLessEqual(pairs, allowed, module)
                        self.assertTrue(all(alias.asname is None for alias in node.names), module)
            with self.subTest(module=name):
                self.assertEqual(imported_external, allowed)

    def test_no_clock_random_float_or_forbidden_names(self):
        for name, tree in _trees().items():
            with self.subTest(module=name):
                for node in ast.walk(tree):
                    if isinstance(node, ast.Attribute):
                        self.assertNotIn(node.attr, {"now", "utcnow", "today"})
                    if isinstance(node, ast.Constant):
                        self.assertNotIsInstance(node.value, float)
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                        self.assertNotEqual(node.func.id, "float")
                    identifier = (node.id if isinstance(node, ast.Name)
                                  else node.name if isinstance(node, (ast.ClassDef, ast.FunctionDef))
                                  else node.attr if isinstance(node, ast.Attribute) else None)
                    self.assertNotIn(identifier, {"CanonicalModelRef", "ModelEquivalenceRule"})  # GB-1
                for module in _imported_modules(tree):
                    self.assertNotIn(module.split(".")[0], {"time", "random"})

    def test_nothing_outside_offers_imports_offers(self):                    # GB-3
        sources = sorted(PACKAGE.glob("*.py")) + sorted((PACKAGE / "providers").glob("*.py"))
        self.assertTrue(sources)
        for path in sources:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                with self.subTest(path=path.name):
                    if isinstance(node, ast.Import):
                        self.assertFalse([a.name for a in node.names if "offers" in a.name.split(".")])
                    elif isinstance(node, ast.ImportFrom):
                        self.assertNotIn("offers", (node.module or "").split("."))
                        self.assertNotIn("offers", [alias.name for alias in node.names])

    def test_temporal_reads_no_clock(self):
        tree = ast.parse((OFFERS / "temporal.py").read_text(encoding="utf-8"))
        names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.assertFalse(names & {"now", "utcnow", "today"})

    def test_oi14_no_emission_contract_is_declared_in_production_code(self):   # AM-7 §7, static
        for name, tree in _trees().items():
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    called = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
                    with self.subTest(module=name):
                        self.assertNotEqual(called, "DiscriminatorEmission")

    def test_package_init_has_no_reexports(self):
        body = ast.parse((OFFERS / "__init__.py").read_text(encoding="utf-8")).body
        self.assertEqual(len(body), 1)
        self.assertIsInstance(body[0], ast.Expr)
        self.assertIsInstance(body[0].value, ast.Constant)
        self.assertIsInstance(body[0].value.value, str)


if __name__ == "__main__":
    unittest.main()

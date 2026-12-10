import copy
import json
import unittest
from pathlib import Path

from balag.errors import BalagError
from balag.schemas import catalog, document, validate
from balag.project import read, load

ROOT = Path(__file__).resolve().parents[1]


class InstrumentSchemaCacheTests(unittest.TestCase):
    def setUp(self):
        from balag.schemas import _compiled_instrument_validator

        _compiled_instrument_validator.cache_clear()
        self.addCleanup(_compiled_instrument_validator.cache_clear)

    def test_static_template_is_built_once_but_each_changed_instrument_is_validated(self):
        from unittest.mock import patch
        from balag import circuit20
        from test_circuit_variation_source import instrument

        value = instrument()
        before = copy.deepcopy(value)
        with patch.object(circuit20, 'document', wraps=circuit20.document) as builder:
            circuit20.validate_instrument(value, 'cold')
            circuit20.validate_instrument(value, 'warm')
            self.assertEqual(builder.call_count, 1)
            invalid = copy.deepcopy(value)
            invalid['unexpected_field'] = True
            with self.assertRaises(BalagError):
                circuit20.validate_instrument(invalid, 'changed input')
            self.assertEqual(builder.call_count, 1)
            # Public inspection still constructs independent mutable documents.
            shown = circuit20.document('instrument-v20')
            shown.clear()
            circuit20.validate_instrument(value, 'after public mutation')
            self.assertIn('oneOf', circuit20.document('instrument-v20'))
        self.assertEqual(value, before)

    def test_factory_identity_and_private_schema_copy_prevent_cross_schema_poisoning(self):
        from balag.schemas import _instrument_schema_error

        schema = {'type': 'integer', 'minimum': 0}
        def first(name):
            return schema
        def other(name):
            return {'type': 'string'}
        self.assertIsNone(_instrument_schema_error(1, first, 'same-name'))
        schema.clear()  # The compiled policy owns a deep copy.
        self.assertIsNotNone(_instrument_schema_error(-1, first, 'same-name'))
        self.assertIsNotNone(_instrument_schema_error(1, other, 'same-name'))
        self.assertIsNone(_instrument_schema_error('valid', other, 'same-name'))

    def test_template_cache_is_bounded_and_does_not_cache_instrument_results(self):
        from balag.schemas import _compiled_instrument_validator, _instrument_schema_error

        built = []
        def builder(name):
            built.append(name)
            return {'type': 'integer', 'minimum': 0}
        for index in range(70):
            self.assertIsNone(_instrument_schema_error(index, builder, str(index)))
        self.assertEqual(_compiled_instrument_validator.cache_info().currsize, 64)
        self.assertIsNotNone(_instrument_schema_error(-1, builder, '69'))
        self.assertEqual(len(built), 70)
        self.assertIsNone(_instrument_schema_error(0, builder, '0'))
        self.assertEqual(len(built), 71)


class SchemaTests(unittest.TestCase):
    def test_schemas_are_valid_and_describe_all_starter_source(self):
        from jsonschema import Draft202012Validator

        for name in catalog():
            schema = document(name)
            Draft202012Validator.check_schema(schema)
            json.dumps(schema, allow_nan=False)
        root = ROOT / "examples/techno"
        for name, file in [
            ("project", "balag.toml"),
            ("patterns", "patterns.toml"),
            ("arrangement", "arrangement.toml"),
        ]:
            validate(read(root / file), name)
        for path in (root / "instruments").glob("*.toml"):
            validate(read(path), "instrument")
        self.assertEqual(load(root).config["bars"], 32)

    def test_source_types_and_unknown_fields_rejected_structurally(self):
        config = read(ROOT / "examples/techno/balag.toml")
        for key, bad in [
            ("schema_version", True),
            ("bars", "32"),
            ("title", 12),
            ("sample_rate", 1000000),
            ("unknown", 3),
            ("tempo", float("nan")),
        ]:
            candidate = copy.deepcopy(config)
            candidate[key] = bad
            with self.subTest(field=key), self.assertRaises(BalagError):
                validate(candidate, "project", "balag.toml")

    def test_graph_and_sample_are_mutually_exclusive(self):
        graph = read(ROOT / "examples/techno/instruments/kick.toml")
        validate(graph, "instrument")
        graph["sample"] = "sample-example"
        with self.assertRaises(BalagError):
            validate(graph, "instrument")
        validate(
            {"id": "one", "sample": "sample-example", "envelope": {"attack": 0.01, "decay": 0.2}},
            "instrument",
        )

    def test_documents_are_independent_and_targets_have_exact_pairs(self):
        first = document("project")
        first["properties"].clear()
        self.assertIn("tempo", document("project")["properties"])
        validate({"integrated_lufs": [-14, -11]}, "targets")
        for value in ([1], [1, 2, 3], [True, 2], ["low", 2]):
            with self.subTest(value=value), self.assertRaises(BalagError):
                validate({"metric": value}, "targets")

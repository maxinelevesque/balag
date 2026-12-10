"""Independent physical interval, lifecycle, correlation and bath math checks."""
import copy
import math
from pathlib import Path
import subprocess
import sys
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from balag import circuit_variation as variation
from balag.errors import BalagError

ROOT = Path(__file__).resolve().parents[1]


def instrument():
    value = tomllib.loads((ROOT/'examples/circuit-voice/instruments/lead.toml').read_text())
    value['circuit_variation'] = {'contract':variation.CONTRACT,'seed':41,'amount':1,'lifecycle':'per_attack',
        'components':[{'id':name,'target':target,'tolerance_fraction':tolerance,
            'correlation_group':group,'channels':channel} for name,target,tolerance,group,channel in (
            ('osc-cap','node:carrier.capacitance_f',.02,'osc-cap','shared'),
            ('vca-bias','processor:vca.bias_resistance_ohm',.01,'bias','independent'),
            ('vca-load','processor:vca.load_resistance_ohm',.01,'bias','independent'),
            ('env-cap','envelope:amplitude.capacitance_f',.02,'env-cap','shared'))],
        'thermal':{'resistance_k_per_w':20,'capacitance_j_per_k':2,'initial_offset_k':-8,
            'ambient_offset_k':12,'time_origin':'project','processors':['vca','filter'],
            'oscillator_current_tempco_per_k':{'carrier':.001}}}
    return value


class ComponentVariationSourceTests(unittest.TestCase):
    def test_fixed_realization_is_repeatable_nonmutating_and_channel_explicit(self):
        value = instrument()
        before = copy.deepcopy(value)
        result = variation.realize(value,project_seed=1901,attack_id='phrase-held/n0')
        self.assertEqual(value,before)
        self.assertEqual(result,variation.realize(value,project_seed=1901,attack_id='phrase-held/n0'))
        self.assertEqual(*result['node:carrier.capacitance_f'])
        self.assertNotEqual(*result['processor:vca.bias_resistance_ohm'])
        nominal = value['wave_processors'][-1]
        for channel in (0,1):
            # Deliberately correlated physical resistors keep their ratio,
            # allowing only declared native binary32 encoding error.
            ratio = result['processor:vca.load_resistance_ohm'][channel]/result['processor:vca.bias_resistance_ohm'][channel]
            self.assertAlmostEqual(ratio,nominal['load_resistance_ohm']/nominal['bias_resistance_ohm'],delta=2e-8)

    def test_per_attack_and_per_instrument_lifetimes_are_distinct(self):
        value = instrument()
        first = variation.realize(value,project_seed=1,attack_id='a')
        second = variation.realize(value,project_seed=1,attack_id='b')
        self.assertNotEqual(first,second)
        value['circuit_variation']['lifecycle'] = 'per_instrument'
        self.assertEqual(variation.realize(value,project_seed=1,attack_id='a'),variation.realize(value,project_seed=1,attack_id='b'))
        self.assertNotEqual(first,variation.realize(value,project_seed=2,attack_id='a'))
        self.assertEqual(first,variation.realize(instrument(),project_seed=1,attack_id='a'))

    def test_sha_extreme_buckets_remain_strictly_inside_unit_interval(self):
        spec = instrument()['circuit_variation']
        for raw in (bytes(32),bytes([255])*32):
            with patch.object(variation.hashlib,'sha256',return_value=SimpleNamespace(digest=lambda:raw)):
                draw = variation.unit_draw(spec,project_seed=0,instrument_id='lead',attack_id='a',group='g',channel=-1)
                self.assertGreater(draw,-1)
                self.assertLess(draw,1)

    def test_rc_time_and_vca_bias_box_couplings_are_refused(self):
        for change,message in (
                (lambda p:p['envelope'].update(capacitance_f=1e-8,attack_resistance_ohm=1010),'RC product'),
                (lambda p:p['wave_processors'][-1].update(bias_resistance_ohm=10000,load_resistance_ohm=20000),'VCA bias/load')):
            value = instrument()
            change(value)
            with self.assertRaisesRegex(BalagError,message):
                variation.validate(value)

    def test_unknown_targets_duplicate_correlations_nonfinite_and_channel_forgeries_fail(self):
        mutations = [
            lambda s:s['components'][0].update(target='node:carrier.frequency'),
            lambda s:s['components'].append(copy.deepcopy(s['components'][0])),
            lambda s:s['components'][0].update(tolerance_fraction=float('nan')),
            lambda s:s['components'][0].update(channels='independent'),
            lambda s:s['components'][1].update(channels='shared'),
            lambda s:s.update(seed=True),
            lambda s:s['thermal']['processors'].append('imaginary'),
            lambda s:s['thermal'].update(initial_offset_k=80)]
        for mutate in mutations:
            value = instrument()
            mutate(value['circuit_variation'])
            with self.assertRaises(BalagError):
                variation.validate(value)

    def test_every_seed_is_inside_the_declared_box_and_whole_box_release_bound(self):
        value = instrument()
        bounds = variation.intervals(value)
        seen = set()
        for seed in range(64):
            realized = variation.realize(value,project_seed=seed,attack_id='same-anchor')
            seen.add(tuple(realized['node:carrier.capacitance_f']))
            for target,channels in realized.items():
                for physical in channels:
                    self.assertLessEqual(variation.binary32(bounds[target]['minimum']),physical)
                    self.assertLessEqual(physical,variation.binary32(bounds[target]['maximum']))
            c = realized['envelope:amplitude.capacitance_f'][0]
            r = value['envelope']['release_resistance_ohm']
            independent = r*c*math.log(value['envelope']['supply_v']/value['envelope']['done_voltage_v'])+65/24000
            self.assertGreaterEqual(variation.release_bound(value,sample_rate=24000),independent)
        self.assertEqual(len(seen),64)

    def test_thermal_bath_has_declared_initial_limit_time_constant_and_composition(self):
        thermal = instrument()['circuit_variation']['thermal']
        self.assertEqual(variation.thermal_offset(thermal,0),-8)
        self.assertAlmostEqual(variation.thermal_offset(thermal,40),12-20/math.e)
        self.assertEqual(variation.thermal_offset(thermal,65536),12)
        for first,second in ((1,2),(40,70),(1000,100)):
            advanced = {**thermal,'initial_offset_k':variation.thermal_offset(thermal,first)}
            self.assertAlmostEqual(variation.thermal_offset(advanced,second),variation.thermal_offset(thermal,first+second),places=12)
        for time in (-1,True,float('nan')):
            with self.assertRaises(BalagError):
                variation.thermal_offset(thermal,time)
        with self.assertRaises(BalagError):
            variation.thermal_offset({**thermal,'resistance_k_per_w':0},1)

    def test_import_and_schema_never_load_audio_numeric_or_provider_stacks(self):
        code = ('import balag.circuit_variation as v,sys; v.schema(); '
            'assert not any(n.split(".")[0] in {"numpy","scipy","supriya","modal"} for n in sys.modules)')
        subprocess.run([sys.executable,'-c',code],check=True,timeout=15)

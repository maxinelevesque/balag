"""Private typed material source to backend-neutral modal descriptors."""
from dataclasses import asdict

from .errors import BalagError
from .modal22 import MODEL,ModalBlock,StringParameters,PlateParameters
from .tine_bank22 import BodyParameters

STRING = {
    'length_m':(.1,2), 'linear_density_kg_per_m':(1e-5,.01),
    'pluck_position':(.02,.98), 'pickup_position':(.02,.98), 'body_contact_position':(.02,.98),
    'pluck_static_displacement_m':(1e-6,.003), 'pluck_seconds':(.0001,.05),
    'held_t60_seconds':(.01,30), 'released_t60_seconds':(.005,30), 'high_mode_loss':(0,2),
    'touch_exponent':(.25,4), 'pickup_flux_wb':(1e-7,.001), 'pickup_gap_m':(.00025,.01),
    'pickup_offset_m':(-.004,.004),
}
PLATE = {
    'young_modulus_pa':(1e9,3e11), 'density_kg_per_m3':(1000,20000), 'thickness_m':(.0001,.01),
    'poisson_ratio':(0,.49), 'aspect_ratio':(.5,2),
    'strike_x':(.02,.98), 'strike_y':(.02,.98), 'pickup_x':(.02,.98), 'pickup_y':(.02,.98),
    'body_contact_x':(.02,.98), 'body_contact_y':(.02,.98),
    'hammer_impulse_ns':(1e-8,.01), 'hammer_seconds':(.0001,.005),
    'held_t60_seconds':(.01,30), 'released_t60_seconds':(.005,30), 'high_mode_loss':(0,2),
    'touch_exponent':(.25,4), 'velocity_sensitivity_v_per_mps':(1e-7,10),
}


def instrument_schema():
    from .schemas import ID,_object,_number
    from .source22 import BODY
    branches = []
    for family,table in (('string',STRING),('plate',PLATE)):
        physical = {name:_number(low,high) for name,(low,high) in table.items()}
        physical.update(model={'const':MODEL},family={'const':family},mode_count=_number(2,8,integer=True),
            output_volts_per_fs=_number(.001,10),
            body=_object({n:_number(low,high) for n,(_,low,high) in BODY.items()},tuple(BODY)))
        branches.append(_object({'id':ID,'mechanical':_object(physical,tuple(physical)),
            'envelope':_object({'type':{'const':'mechanical'}},('type',)),
            'quality':_object({'oversample':{'enum':[1,2,4]}},('oversample',))},
            ('id','mechanical','envelope','quality')))
    return {'oneOf':branches}


def default_instrument(name,family):
    if family not in ('string','plate'):
        raise BalagError('Modal family must be string or plate.')
    from .source22 import BODY
    cls = StringParameters if family == 'string' else PlateParameters
    b = asdict(BodyParameters())
    return {'id':name,'envelope':{'type':'mechanical'},'quality':{'oversample':2},
        'mechanical':{'model':MODEL,'family':family,'output_volts_per_fs':.02,
                      **asdict(cls()),'body':{n:b[target] for n,(target,_,_) in BODY.items()}}}


def material(patch):
    physical = patch['mechanical']
    family = physical['family']
    if family not in ('string','plate'):
        raise BalagError('Unknown modal physical family.')
    cls = StringParameters if family == 'string' else PlateParameters
    table = STRING if family == 'string' else PLATE
    return cls(mode_count=physical['mode_count'],**{name:physical[name] for name in table})


def parameters(patch,frequency,rate):
    from .source22 import BODY
    from .circuit18 import native_control as encoded
    value,_ = material(patch).block(frequency,rate)
    # Every derived SI coefficient is encoded inward once. Both backend and
    # reference use these exact delivered values, not nominal material doubles.
    header = [len(value.modes),value.kind,encoded(value.amount,1e-8,.01 if value.kind == 0 else 1000),
        encoded(value.seconds,.0001,.05),encoded(value.touch_exponent,.25,4),value.output_kind,
        encoded(value.sensitivity,1e-7,.001 if value.output_kind else 10),
        encoded(value.gap,.00025,.01),encoded(value.offset,-.004,.004)]
    for mass,f,held,released,force,pickup,contact in value.modes:
        held = encoded(held,.0001,30)
        header.extend((encoded(mass,1e-8,10),encoded(f,10,.35*rate),held,encoded(released,.0001,held),
                       encoded(force,-1,1),encoded(pickup,-1,1),encoded(contact,-1,1)))
    header.extend([0.]*(65-len(header)))
    block = ModalBlock.unpack(tuple(header))
    block.validate(rate)
    body = BodyParameters(**{target:encoded(patch['mechanical']['body'][name],low,high)
                            for name,(target,low,high) in BODY.items()})
    body.validate()
    return block,body


def describe(patch,frequency,rate):
    original,derived = material(patch).block(frequency,rate)
    block,_ = parameters(patch,frequency,rate)
    return {'family':patch['mechanical']['family'],'modes':len(block.modes),
            'mode_frequency_hz':[row[1] for row in block.modes],
            'effective_modal_mass_kg':[row[0] for row in block.modes],
            'derived_geometry':derived,'exciter':'finite_rising_pluck_force' if original.kind else 'finite_half_sine_impulse',
            'transducer':'gaussian_flux_derivative' if original.output_kind else 'velocity_proportional_sensor',
            'state':'Fixed geometry/keys and reciprocal body; positive damping selects key/pedal response.'}

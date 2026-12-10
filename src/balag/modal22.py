"""Owned reduced string/plate geometry and dense coupled reference.

String: fixed-end sine modes, tension chosen for the written fundamental.
Plate: simply supported linear Kirchhoff plate, dimensions chosen for pitch.
Exciters and transducers are declared approximations, with no fitted samples.
"""
from dataclasses import dataclass
import math

from .errors import BalagError
from .mechanics22 import LinearMechanics, factor, finite
from .tine_bank22 import BodyParameters

MODEL = 'modal_bank_v1'
MAX_MODES = 8
PACKET_SIZE = 65  # 9header values + 8modes x7physical values


@dataclass(frozen=True)
class ModalBlock:
    kind: int  # 0normalized half-sine impulse; 1finite rising pluck force
    amount: float  # N.s for0, peak N for1
    seconds: float
    touch_exponent: float
    output_kind: int  # 0velocity-proportional linear sensor, 1Gaussian flux pickup
    sensitivity: float  # V/(m/s) for0, Wb for1
    gap: float
    offset: float
    # Each row: effective mass/kg, uncoupled Hz, held/releasedT60/s,
    # point force, pickup and common-body contact mode-shape projections.
    modes: tuple

    def packet(self):
        values = [len(self.modes), self.kind, self.amount, self.seconds, self.touch_exponent,
                  self.output_kind, self.sensitivity, self.gap, self.offset]
        for row in self.modes:
            values.extend(row)
        return tuple(values+[0.]*(PACKET_SIZE-len(values)))

    @classmethod
    def unpack(cls, packet):
        if len(packet) != PACKET_SIZE:
            raise BalagError('Modal descriptor requires exactly65values.')
        count = packet[0]
        if type(count) not in (int,float) or not math.isfinite(count) or int(count) != count or not 1 <= count <= 8:
            raise BalagError('Modal descriptor needs1..8modes.')
        n = int(count)
        if any(v != 0 for v in packet[9+7*n:]):
            raise BalagError('Unused modal descriptor slots must be zero.')
        if packet[1] not in (0,1) or packet[5] not in (0,1):
            raise BalagError('Unknown modal exciter/transducer.')
        return cls(int(packet[1]),*packet[2:5],int(packet[5]),*packet[6:9],
                   tuple(tuple(packet[9+7*i:16+7*i]) for i in range(n)))

    def validate(self, rate):
        finite(rate,8000,384000,'modal processing rate')
        if self.kind not in (0,1) or self.output_kind not in (0,1) or not 1 <= len(self.modes) <= 8:
            raise BalagError('Invalid modal exciter/transducer/count.')
        finite(self.amount,1e-8,1000 if self.kind else .01,'modal force or impulse')
        finite(self.seconds,.0001,.05,'modal excitation duration')
        finite(self.touch_exponent,.25,4,'modal touch exponent')
        finite(self.sensitivity,1e-7,10 if not self.output_kind else .001,'modal sensor sensitivity')
        finite(self.gap,.00025,.01,'modal pickup gap')
        finite(self.offset,-.004,.004,'modal pickup offset')
        for m,f,held,released,force,pickup,contact in self.modes:
            finite(m,1e-8,10,'effective modal mass')
            finite(f,10,.35*rate,'modal frequency/rate margin')
            finite(held,.0001,30,'held modal T60')
            finite(released,.0001,held,'released modal T60')
            for w in (force,pickup,contact):
                finite(w,-1,1,'modal shape projection')


def _count(value):
    if type(value) is not int or not 2 <= value <= 8:
        raise BalagError('String/plate mode_count must be an integer2..8.')
    return value


def _loss(held,released,slope,ratio):
    finite(held,.01,30,'held T60')
    finite(released,.005,held,'released T60')
    finite(slope,0,2,'modal loss slope')
    return held/(1+slope*(ratio*ratio-1)),released/(1+slope*(ratio*ratio-1))


@dataclass(frozen=True)
class StringParameters:
    mode_count: int = 8
    length_m: float = .65
    linear_density_kg_per_m: float = .0004
    pluck_position: float = .23
    pickup_position: float = .17
    body_contact_position: float = .87
    pluck_static_displacement_m: float = .0002
    pluck_seconds: float = .008
    held_t60_seconds: float = 5
    released_t60_seconds: float = .12
    high_mode_loss: float = .02
    touch_exponent: float = 1.4
    pickup_flux_wb: float = .00005
    pickup_gap_m: float = .001
    pickup_offset_m: float = .0006

    def block(self, frequency, rate):
        n = _count(self.mode_count)
        frequency = finite(frequency,40,2000,'string fundamental')
        length = finite(self.length_m,.1,2,'string length')
        density = finite(self.linear_density_kg_per_m,1e-5,.01,'string linear density')
        for p in (self.pluck_position,self.pickup_position,self.body_contact_position):
            finite(p,.02,.98,'string point position')
        displacement = finite(self.pluck_static_displacement_m,1e-6,.003,'isolated static pluck displacement')
        tension = density*(2*length*frequency)**2
        finite(tension,.0001,5000,'derived string tension')
        mass = density*length/2
        modes = []
        compliance = 0.
        for k in range(1,n+1):
            f = frequency*k
            held,released = _loss(self.held_t60_seconds,self.released_t60_seconds,self.high_mode_loss,k)
            exciter,pickup,contact = (math.sin(k*math.pi*p) for p in
                                    (self.pluck_position,self.pickup_position,self.body_contact_position))
            modes.append((mass,f,held,released,exciter,pickup,contact))
            compliance += exciter*exciter/(mass*(2*math.pi*f)**2)
        force = displacement/compliance
        result = ModalBlock(1,force,self.pluck_seconds,self.touch_exponent,1,self.pickup_flux_wb,
                            self.pickup_gap_m,self.pickup_offset_m,tuple(modes))
        result.validate(rate)
        return result,{'tension_n':tension,'length_m':length,'linear_density_kg_per_m':density,
                       'static_compliance_m_per_n':compliance,'isolated_peak_pluck_force_n':force,
                       'scope':'Truncated fixed-end string; finite force rise/release, not solved pick contact or exact triangular initialization.'}


@dataclass(frozen=True)
class PlateParameters:
    mode_count: int = 8
    young_modulus_pa: float = 7e10
    density_kg_per_m3: float = 2700
    thickness_m: float = .001
    poisson_ratio: float = .33
    aspect_ratio: float = 1.7
    strike_x: float = .31
    strike_y: float = .37
    pickup_x: float = .41
    pickup_y: float = .29
    body_contact_x: float = .73
    body_contact_y: float = .68
    hammer_impulse_ns: float = .001
    hammer_seconds: float = .0007
    held_t60_seconds: float = 5
    released_t60_seconds: float = .2
    high_mode_loss: float = .04
    touch_exponent: float = 1.6
    velocity_sensitivity_v_per_mps: float = .2

    def block(self, frequency, rate):
        count = _count(self.mode_count)
        frequency = finite(frequency,40,2000,'plate fundamental')
        e = finite(self.young_modulus_pa,1e9,3e11,'plate Young modulus')
        rho = finite(self.density_kg_per_m3,1000,20000,'plate density')
        h = finite(self.thickness_m,.0001,.01,'plate thickness')
        nu = finite(self.poisson_ratio,0,.49,'plate Poisson ratio')
        aspect = finite(self.aspect_ratio,.5,2,'plate aspect ratio')
        for p in (self.strike_x,self.strike_y,self.pickup_x,self.pickup_y,self.body_contact_x,self.body_contact_y):
            finite(p,.02,.98,'plate point position')
        rigidity = e*h**3/(12*(1-nu*nu))
        wave = math.sqrt(rigidity/(rho*h))
        length = math.sqrt(math.pi*.5*wave*(1+1/aspect**2)/frequency)
        width = aspect*length
        finite(length,.01,10,'derived plate length')
        mass = rho*h*length*width/4
        pairs = sorted(((m,n) for m in range(1,5) for n in range(1,5)),
                       key=lambda pair:(pair[0]**2+pair[1]**2/aspect**2,*pair))[:count]
        modes = []
        for m,n in pairs:
            ratio = (m*m+n*n/aspect**2)/(1+1/aspect**2)
            held,released = _loss(self.held_t60_seconds,self.released_t60_seconds,self.high_mode_loss,ratio)
            def shape(x,y):
                return math.sin(m*math.pi*x)*math.sin(n*math.pi*y)
            modes.append((mass,frequency*ratio,held,released,shape(self.strike_x,self.strike_y),
                          shape(self.pickup_x,self.pickup_y),shape(self.body_contact_x,self.body_contact_y)))
        result = ModalBlock(0,self.hammer_impulse_ns,self.hammer_seconds,self.touch_exponent,0,
                            self.velocity_sensitivity_v_per_mps,.001,0,tuple(modes))
        result.validate(rate)
        return result,{'length_m':length,'width_m':width,'flexural_rigidity_nm':rigidity,
                       'effective_modal_mass_kg':mass,'mode_indices':[list(pair) for pair in pairs],
                       'scope':'Linear simply-supported thin plate with projected point force/velocity sensor; not free-edge gong/cymbal nonlinearity or fitted hardware.'}


class ModalReference:
    """Independent small full-matrix oracle; production uses diagonal/rank-one blocks."""
    def __init__(self,blocks,body,rate):
        if not 1 <= len(blocks) <= 3 or not isinstance(body,BodyParameters):
            raise BalagError('Dense modal reference supports1..3blocks.')
        body.validate()
        self.blocks,self.body,self.rate = tuple(blocks),body,rate
        self.offsets = []
        self.mass,self.k = [],[]
        count = sum(len(b.modes) for b in blocks)+1
        self.k = [[0.]*count for _ in range(count)]
        self.links = []
        for block in blocks:
            block.validate(rate)
            at = len(self.mass)
            self.offsets.append(at)
            self.mass.extend(row[0] for row in block.modes)
            spring = body.coupling*block.modes[0][0]*(2*math.pi*block.modes[0][1])**2
            self.links.append(spring)
            for i,row in enumerate(block.modes):
                self.k[at+i][at+i] = row[0]*(2*rate*math.tan(math.pi*row[1]/rate))**2
                self.k[at+i][-1] = self.k[-1][at+i] = -spring*row[6]
                for j,other in enumerate(block.modes):
                    self.k[at+i][at+j] += spring*row[6]*other[6]
            self.k[-1][-1] += spring
        self.mass.append(body.mass)
        self.k[-1][-1] += body.mass*(2*rate*math.tan(math.pi*body.frequency/rate))**2
        self.q,self.v = (0.,)*count,(0.,)*count
        self.strikes,self.positions,self.scales = [0]*len(blocks),[0]*len(blocks),[0.]*len(blocks)
        self.previous = [self.observe(b,0) if b.output_kind else 0. for b in blocks]
        self.factors = {}

    @staticmethod
    def observe(block,displacement):
        return block.sensitivity*math.exp(-.5*((displacement-block.offset)/block.gap)**2)

    def step(self,controls,pedal):
        if len(controls) != len(self.blocks) or type(pedal) is not bool:
            raise BalagError('Invalid modal reference controls.')
        mask = tuple(bool(c[2] or pedal) for c in controls)
        if mask not in self.factors:
            d = [2*row[0]*math.log(1000)/row[2 if opened else 3]
                 for block,opened in zip(self.blocks,mask) for row in block.modes]
            d.append(2*self.body.mass*math.log(1000)/self.body.t60)
            h = 1/self.rate
            matrix = [[h*h*.25*k+(self.mass[i]+h*.5*d[i] if i == j else 0.)
                       for j,k in enumerate(row)] for i,row in enumerate(self.k)]
            self.factors[mask] = LinearMechanics(tuple(self.mass),tuple(d),tuple(tuple(r) for r in self.k),factor(matrix),h)
        force = [0.]*len(self.mass)
        for i,(block,c,at) in enumerate(zip(self.blocks,controls,self.offsets)):
            strike,touch,key_down = c
            if type(strike) is not int or type(key_down) is not bool or not self.strikes[i] <= strike <= min(4096,self.strikes[i]+1):
                raise BalagError('Invalid modal strike/gate sequence.')
            touch = finite(touch,0,1,'modal touch')
            length = max(1,math.floor(block.seconds*self.rate+.5))
            if strike != self.strikes[i]:
                self.strikes[i],self.positions[i] = strike,0
                self.scales[i] = block.amount*touch**block.touch_exponent
                if block.kind == 0:
                    self.scales[i] *= self.rate*math.sin(math.pi/(2*length))
            drive = 0.
            if self.positions[i] < length and self.scales[i] != 0:
                phase = math.pi*(self.positions[i]+.5)/length
                drive = self.scales[i]*(math.sin(phase) if block.kind == 0 else .5*(1-math.cos(phase)))
                self.positions[i] += 1
            for j,row in enumerate(block.modes):
                force[at+j] = drive*row[4]
        s = self.factors[mask]
        q,v = s.step(self.q,self.v,force)
        self.balance = s.balance(self.q,self.v,q,v,force)
        self.q,self.v = q,v
        values,displacements = [],[]
        for i,(block,at) in enumerate(zip(self.blocks,self.offsets)):
            displacement = sum(row[5]*q[at+j] for j,row in enumerate(block.modes))
            obs = self.observe(block,displacement) if block.output_kind else displacement
            values.append(((-1 if block.output_kind else block.sensitivity)*(obs-self.previous[i]))*self.rate)
            self.previous[i] = obs
            displacements.append(displacement)
        return (*values,*displacements,q[-1],s.energy(q,v))

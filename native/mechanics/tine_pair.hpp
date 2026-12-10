// SPDX-License-Identifier: GPL-3.0-or-later
// Reduced force-pulse tine/tonebar and idealized flux pickup. No hardware fit.
#pragma once
#include "linear_mechanics.hpp"
#include <algorithm>

namespace balag_mechanics {
constexpr double pi = 3.1415926535897932384626433832795;
struct TineParameters {
    double frequency=220, tineMass=.01, barMass=.02, barRatio=3.1, coupling=.12;
    double heldT60=5, releasedT60=.12, barT60=3;
    double impulse=.003, hammerSeconds=.001, touchExponent=1.7;
    double flux=1e-4, gap=.001, offset=.0007;
};
inline double pickupFlux(double q, const TineParameters& p) {
    const double x=(q-p.offset)/p.gap;
    return p.flux*std::exp(-.5*x*x);
}
struct TineSample { double voltage, tine, bar, energy, force; };

class TinePair {
    TineParameters p_;
    double rate_, previousFlux_, pulseScale_=0;
    int pulseLength_, pulsePosition_=0, previousStrike_=0;
    Vector q_{}, v_{};
    std::array<double,2> mass_, openD_, closedD_;
    std::array<double,4> stiffness_;
    LinearMechanics open_, closed_;

    static std::array<double,4> stiffness(const TineParameters& p, double rate) {
        if (!finite_between(rate,8000,384000) || !finite_between(p.frequency,40,2000)
            || !finite_between(p.tineMass,.001,.1) || !finite_between(p.barMass,.001,.2)
            || !finite_between(p.barRatio,1.05,8) || !finite_between(p.coupling,0,2))
            throw std::invalid_argument("invalid tine geometry/tuning");
        const double a=1+p.coupling;
        const double d=p.barRatio*p.barRatio+p.coupling*p.tineMass/p.barMass;
        const double b=-p.coupling*std::sqrt(p.tineMass/p.barMass);
        const double disc=std::hypot(a-d,2*b);
        const double lo=(a+d-disc)*.5, hi=(a+d+disc)*.5;
        const double omega=2*rate*std::tan(pi*p.frequency/rate)/std::sqrt(lo);
        const double highest=rate/pi*std::atan(omega*std::sqrt(hi)/(2*rate));
        if (!(lo>0) || highest>.35*rate)
            throw std::invalid_argument("tine upper mode exceeds declared rate margin");
        const double w2=omega*omega, k=p.coupling*p.tineMass*w2;
        return {p.tineMass*w2+k,-k,-k,p.barMass*p.barRatio*p.barRatio*w2+k};
    }
    static double damping(double mass, double t60) {
        if (!finite_between(t60,.01,30)) throw std::invalid_argument("invalid tine T60");
        return 2*mass*std::log(1000.)/t60;
    }
    static int pulseLength(double seconds, double rate) {
        if (!finite_between(seconds,.0001,.005) || !finite_between(rate,8000,384000))
            throw std::invalid_argument("invalid tine hammer width/rate");
        return std::max(1,int(std::floor(seconds*rate+.5)));
    }
public:
    const auto& masses() const { return mass_; }
    const auto& openDamping() const { return openD_; }
    const auto& closedDamping() const { return closedD_; }
    const auto& stiffnessMatrix() const { return stiffness_; }
    TinePair(TineParameters p, double rate) : p_(p), rate_(rate),
        previousFlux_(pickupFlux(0,p)), pulseLength_(pulseLength(p.hammerSeconds,rate)),
        mass_{p.tineMass,p.barMass},
        openD_{damping(p.tineMass,p.heldT60),damping(p.barMass,p.barT60)},
        closedD_{damping(p.tineMass,p.releasedT60),damping(p.barMass,p.barT60)},
        stiffness_(stiffness(p,rate)),
        open_(2,rate,mass_.data(),openD_.data(),stiffness_.data()),
        closed_(2,rate,mass_.data(),closedD_.data(),stiffness_.data()) {
        if (!finite_between(p.impulse,1e-6,.01) || !finite_between(p.hammerSeconds,.0001,.005)
            || !finite_between(p.touchExponent,.25,4) || !finite_between(p.flux,1e-7,.001)
            || !finite_between(p.gap,.00025,.01) || !finite_between(p.offset,-.004,.004)
            || p.releasedT60>p.heldT60)
            throw std::invalid_argument("invalid tine exciter/pickup/release");
    }

    TineSample step(int strike, double touch, bool keyDown, bool pedalDown) {
        // An increment (not gate) excites the existing coordinates. Reset/reverse
        // counters refuse. A new strike replaces only any unfinished force pulse.
        if (strike<previousStrike_ || strike>previousStrike_+1 || strike>4096
            || !finite_between(touch,0,1))
            throw std::invalid_argument("invalid tine strike/touch sequence");
        if (strike!=previousStrike_) {
            pulseScale_=p_.impulse*std::pow(touch,p_.touchExponent)*rate_
                *std::sin(pi/(2*pulseLength_));
            pulsePosition_=0;
        }
        previousStrike_=strike;
        double force[2]={0,0};
        if (pulsePosition_<pulseLength_ && pulseScale_!=0)
            force[0]=pulseScale_*std::sin(pi*(pulsePosition_++ + .5)/pulseLength_);
        (keyDown||pedalDown?open_:closed_).step(q_,v_,force);
        const double flux=pickupFlux(q_[0],p_);
        const double voltage=-(flux-previousFlux_)*rate_;
        previousFlux_=flux;
        double energy=0;
        for (int i=0;i<2;++i) {
            energy+=mass_[i]*v_[i]*v_[i];
            for (int j=0;j<2;++j) energy+=q_[i]*stiffness_[i*2+j]*q_[j];
        }
        if (!finite_between(voltage,-100,100) || !finite_between(energy,0,100))
            throw std::invalid_argument("tine observation/state exceeds bounds");
        return {voltage,q_[0],q_[1],energy*.5,force[0]};
    }
};
} // namespace balag_mechanics

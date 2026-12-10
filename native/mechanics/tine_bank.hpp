// SPDX-License-Identifier: GPL-3.0-or-later
// Two-coordinate local blocks coupled reciprocally to one physical body.
// Implicit midpoint; a scalar Schur complement avoids a dense 65x65 solve.
#pragma once
#include "tine_pair.hpp"

namespace balag_mechanics {
constexpr int maximum_keys=32;
struct BodyParameters { double mass=.15, frequency=120, t60=1.2, coupling=.002; };
struct KeyControls { int strike=0; double touch=0; bool down=false; };
struct BankSample {
    std::array<double,maximum_keys> voltage{}, displacement{};
    double body=0, energy=0;
};
class TineBank {
    struct Block {
        TineParameters p;
        std::array<double,2> mass{}, openD{}, closedD{}, q{}, v{};
        std::array<double,4> k{}, openInverse{}, closedInverse{};
        double link=0, previousFlux=0, pulseScale=0;
        int pulseLength=0, pulsePosition=0, previousStrike=0;
    };
    int count_;
    double rate_, h_, bodyMass_, bodyDamping_, bodyGround_, bodyK_, bodyQ_=0, bodyV_=0;
    std::array<Block,maximum_keys> blocks_{};
    static std::array<double,4> inverse(const Block& b, const std::array<double,2>& damping,
                                        double h) {
        const double a=b.mass[0]+h*.5*damping[0]+h*h*.25*(b.k[0]+b.link);
        const double c=b.mass[1]+h*.5*damping[1]+h*h*.25*b.k[3];
        const double off=h*h*.25*b.k[1], det=a*c-off*off;
        if (!(det>0) || !std::isfinite(det)) throw std::invalid_argument("invalid local Schur block");
        return {c/det,-off/det,-off/det,a/det};
    }
public:
    TineBank(const TineParameters* keys, int count, BodyParameters body, double rate)
        : count_(count), rate_(rate), h_(1/rate), bodyMass_(body.mass),
          bodyDamping_(2*body.mass*std::log(1000.)/body.t60),
          bodyGround_(body.mass*std::pow(2*rate*std::tan(pi*body.frequency/rate),2)), bodyK_(bodyGround_) {
        if (!keys || count<1 || count>maximum_keys || !finite_between(rate,8000,384000)
            || !finite_between(body.mass,.01,10) || !finite_between(body.frequency,20,2000)
            || !finite_between(body.t60,.01,30) || !finite_between(body.coupling,0,.05))
            throw std::invalid_argument("invalid physical bank/body geometry");
        for (int i=0;i<count_;++i) {
            const TinePair checked(keys[i],rate);
            auto& b=blocks_[i]; b.p=keys[i];
            b.mass=checked.masses(); b.openD=checked.openDamping(); b.closedD=checked.closedDamping();
            b.k=checked.stiffnessMatrix();
            // A reciprocal spring from tine to common body. This adds equal
            // diagonal spring terms and negative cross terms in the full K.
            b.link=body.coupling*b.mass[0]*std::pow(2*pi*b.p.frequency,2);
            bodyK_+=b.link;
            b.openInverse=inverse(b,b.openD,h_); b.closedInverse=inverse(b,b.closedD,h_);
            b.previousFlux=pickupFlux(0,b.p);
            b.pulseLength=std::max(1,int(std::floor(b.p.hammerSeconds*rate+.5)));
        }
    }
    int keys() const { return count_; }
    BankSample step(const KeyControls* controls, bool pedal) {
        if (!controls) throw std::invalid_argument("missing physical key controls");
        std::array<std::array<double,2>,maximum_keys> solved{}, response{};
        double bodyRhs=(bodyMass_-h_*.5*bodyDamping_)*bodyV_
            -h_*h_*.25*bodyK_*bodyV_-h_*bodyK_*bodyQ_;
        double schur=bodyMass_+h_*.5*bodyDamping_+h_*h_*.25*bodyK_;
        for (int i=0;i<count_;++i) {
            auto& b=blocks_[i]; const auto& c=controls[i];
            if (c.strike<b.previousStrike || c.strike>b.previousStrike+1 || c.strike>4096
                || !finite_between(c.touch,0,1)) throw std::invalid_argument("invalid bank key sequence");
            if (c.strike!=b.previousStrike) {
                b.pulseScale=b.p.impulse*std::pow(c.touch,b.p.touchExponent)*rate_*std::sin(pi/(2*b.pulseLength));
                b.pulsePosition=0;
            }
            b.previousStrike=c.strike;
            double force=0;
            if (b.pulsePosition<b.pulseLength && b.pulseScale!=0)
                force=b.pulseScale*std::sin(pi*(b.pulsePosition++ + .5)/b.pulseLength);
            const auto& damping=(c.down||pedal)?b.openD:b.closedD;
            const auto& inv=(c.down||pedal)?b.openInverse:b.closedInverse;
            double rhs[2];
            for (int a=0;a<2;++a) {
                double kq=0,kv=0;
                for (int j=0;j<2;++j) { kq+=b.k[a*2+j]*b.q[j]; kv+=b.k[a*2+j]*b.v[j]; }
                if (a==0) { kq+=b.link*(b.q[0]-bodyQ_); kv+=b.link*(b.v[0]-bodyV_); }
                rhs[a]=(b.mass[a]-h_*.5*damping[a])*b.v[a]-h_*h_*.25*kv-h_*kq+(a==0?h_*force:0);
            }
            const double cross=-h_*h_*.25*b.link;
            for (int a=0;a<2;++a) {
                solved[i][a]=inv[a*2]*rhs[0]+inv[a*2+1]*rhs[1];
                response[i][a]=inv[a*2]*cross;
            }
            bodyRhs+=h_*h_*.25*b.link*b.v[0]+h_*b.link*b.q[0]-cross*solved[i][0];
            schur-=cross*response[i][0];
        }
        if (!(schur>0) || !std::isfinite(schur)) throw std::invalid_argument("invalid body Schur complement");
        const double bodyNext=bodyRhs/schur;
        bodyQ_+=h_*.5*(bodyV_+bodyNext); bodyV_=bodyNext;
        BankSample result;
        double energy=bodyMass_*bodyV_*bodyV_+bodyGround_*bodyQ_*bodyQ_;
        for (int i=0;i<count_;++i) {
            auto& b=blocks_[i];
            for (int a=0;a<2;++a) {
                const double next=solved[i][a]-response[i][a]*bodyNext;
                b.q[a]+=h_*.5*(b.v[a]+next); b.v[a]=next;
                if (!finite_between(b.q[a],-.1,.1) || !finite_between(b.v[a],-1000,1000))
                    throw std::invalid_argument("physical bank state exceeds bounds");
            }
            for (int a=0;a<2;++a) {
                energy+=b.mass[a]*b.v[a]*b.v[a];
                for (int j=0;j<2;++j) energy+=b.q[a]*b.k[a*2+j]*b.q[j];
            }
            energy+=b.link*std::pow(b.q[0]-bodyQ_,2);
            const double flux=pickupFlux(b.q[0],b.p);
            result.voltage[i]=-(flux-b.previousFlux)*rate_; b.previousFlux=flux;
            result.displacement[i]=b.q[0];
        }
        result.body=bodyQ_; result.energy=energy*.5;
        if (!finite_between(result.energy,0,100) || !finite_between(bodyQ_,-.1,.1)
            || !finite_between(bodyV_,-1000,1000)) throw std::invalid_argument("invalid bank energy/body");
        return result;
    }
};
} // namespace balag_mechanics

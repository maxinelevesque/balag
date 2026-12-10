// SPDX-License-Identifier: GPL-3.0-or-later
// Fixed modal blocks, reciprocal point-spring body, implicit midpoint.
// Diagonal + rank-one local matrices: O(keys*modes) per sample, no heap.
#pragma once
#include "linear_mechanics.hpp"
#include <algorithm>

namespace balag_modal {
using balag_mechanics::finite_between;
constexpr int max_keys=32, max_modes=8, packet_size=65;
constexpr double pi=3.1415926535897932384626433832795;
using V=std::array<double,max_modes>;
struct Body { double mass=.15, frequency=120, t60=1.2, coupling=.002; };
struct Controls { int strike=0; double touch=0; bool down=false; };
struct Sample {
    std::array<double,max_keys> voltage{},displacement{};
    double body=0,energy=0;
};
class ModalBank {
    struct Inverse { V diagonal{}; double rank=1; };
    struct Block {
        int n=0,kind=0,output=0,previousStrike=0,length=0,position=0;
        double amount=0,touchExponent=1,sensitivity=0,gap=0,offset=0;
        double link=0,scale=0,previousObservation=0;
        V mass{},ground{},openD{},closedD{},excite{},pickup{},contact{},q{},v{};
        Inverse open,closed;
    };
    int count_;
    double rate_,h_,bodyMass_,bodyD_,bodyGround_,bodyK_,bodyQ_=0,bodyV_=0;
    std::array<Block,max_keys> blocks_{};
    static Inverse inverse(const Block& b,const V& d,double h) {
        Inverse out;
        double sum=0;
        for (int j=0;j<b.n;++j) {
            const double a=b.mass[j]+h*.5*d[j]+h*h*.25*b.ground[j];
            if (!(a>0) || !std::isfinite(a)) throw std::invalid_argument("invalid modal diagonal");
            out.diagonal[j]=1/a;
            sum+=b.contact[j]*b.contact[j]/a;
        }
        out.rank=1/(1+h*h*.25*b.link*sum);
        if (!(out.rank>0) || !std::isfinite(out.rank)) throw std::invalid_argument("invalid modal rank factor");
        return out;
    }
    static double flux(const Block& b,double q) {
        const double x=(q-b.offset)/b.gap;
        return b.sensitivity*std::exp(-.5*x*x);
    }
public:
    ModalBank(const double* packets,int count,Body body,double rate) : count_(count),rate_(rate),h_(1/rate),
        bodyMass_(body.mass),bodyD_(2*body.mass*std::log(1000.)/body.t60),
        bodyGround_(body.mass*std::pow(2*rate*std::tan(pi*body.frequency/rate),2)),bodyK_(bodyGround_) {
        if (!packets || count<1 || count>max_keys || !finite_between(rate,8000,384000)
            || !finite_between(body.mass,.01,10) || !finite_between(body.frequency,20,2000)
            || !finite_between(body.t60,.01,30) || !finite_between(body.coupling,0,.05))
            throw std::invalid_argument("invalid modal bank/body");
        for (int i=0;i<count;++i) {
            auto& b=blocks_[i]; const double* p=packets+i*packet_size;
            if (!finite_between(p[0],1,max_modes) || p[0]!=std::floor(p[0])
                || (p[1]!=0 && p[1]!=1) || (p[5]!=0 && p[5]!=1)
                || !finite_between(p[2],1e-8,p[1]==0?.01:1000)
                || !finite_between(p[3],.0001,.05) || !finite_between(p[4],.25,4)
                || !finite_between(p[6],1e-7,p[5]==0?10:.001)
                || !finite_between(p[7],.00025,.01) || !finite_between(p[8],-.004,.004))
                throw std::invalid_argument("invalid modal exciter/pickup");
            b.n=int(p[0]); b.kind=int(p[1]); b.output=int(p[5]); b.amount=p[2];
            b.length=std::max(1,int(std::floor(p[3]*rate+.5))); b.touchExponent=p[4];
            b.sensitivity=p[6]; b.gap=p[7]; b.offset=p[8];
            for (int j=0;j<b.n;++j) {
                const double* r=p+9+7*j;
                if (!finite_between(r[0],1e-8,10) || !finite_between(r[1],10,.35*rate)
                    || !finite_between(r[2],.0001,30) || !finite_between(r[3],.0001,r[2])
                    || !finite_between(r[4],-1,1) || !finite_between(r[5],-1,1)
                    || !finite_between(r[6],-1,1)) throw std::invalid_argument("invalid modal coordinate");
                b.mass[j]=r[0]; b.ground[j]=r[0]*std::pow(2*rate*std::tan(pi*r[1]/rate),2);
                b.openD[j]=2*r[0]*std::log(1000.)/r[2]; b.closedD[j]=2*r[0]*std::log(1000.)/r[3];
                b.excite[j]=r[4]; b.pickup[j]=r[5]; b.contact[j]=r[6];
            }
            for (int j=9+7*b.n;j<packet_size;++j) if (p[j]!=0)
                throw std::invalid_argument("nonzero unused modal descriptor");
            b.link=body.coupling*b.mass[0]*std::pow(2*pi*p[10],2);
            bodyK_+=b.link;
            b.open=inverse(b,b.openD,h_); b.closed=inverse(b,b.closedD,h_);
            b.previousObservation=b.output?flux(b,0):0;
        }
    }
    Sample step(const Controls* controls,bool pedal) {
        if (!controls) throw std::invalid_argument("missing modal controls");
        std::array<V,max_keys> solved{},response{};
        double bodyRhs=(bodyMass_-h_*.5*bodyD_)*bodyV_-h_*h_*.25*bodyK_*bodyV_-h_*bodyK_*bodyQ_;
        double schur=bodyMass_+h_*.5*bodyD_+h_*h_*.25*bodyK_;
        for (int i=0;i<count_;++i) {
            auto& b=blocks_[i]; const auto& c=controls[i];
            if (c.strike<b.previousStrike || c.strike>b.previousStrike+1 || c.strike>4096
                || !finite_between(c.touch,0,1)) throw std::invalid_argument("invalid modal key sequence");
            if (c.strike!=b.previousStrike) {
                b.scale=b.amount*std::pow(c.touch,b.touchExponent);
                if (b.kind==0) b.scale*=rate_*std::sin(pi/(2*b.length));
                b.position=0;
            }
            b.previousStrike=c.strike;
            double force=0;
            if (b.position<b.length && b.scale!=0) {
                const double phase=pi*(b.position++ + .5)/b.length;
                force=b.scale*(b.kind==0?std::sin(phase):.5*(1-std::cos(phase)));
            }
            const auto& inv=(c.down||pedal)?b.open:b.closed;
            const auto& damping=(c.down||pedal)?b.openD:b.closedD;
            double contactQ=0,contactV=0;
            for (int j=0;j<b.n;++j) { contactQ+=b.contact[j]*b.q[j]; contactV+=b.contact[j]*b.v[j]; }
            double projection=0;
            V base{};
            for (int j=0;j<b.n;++j) {
                const double kq=b.ground[j]*b.q[j]+b.link*b.contact[j]*(contactQ-bodyQ_);
                const double kv=b.ground[j]*b.v[j]+b.link*b.contact[j]*(contactV-bodyV_);
                const double rhs=(b.mass[j]-h_*.5*damping[j])*b.v[j]-h_*h_*.25*kv-h_*kq+h_*force*b.excite[j];
                base[j]=inv.diagonal[j]*rhs;
                projection+=b.contact[j]*base[j];
            }
            const double alpha=h_*h_*.25*b.link;
            double sumSolved=0,sumResponse=0;
            for (int j=0;j<b.n;++j) {
                const double weight=inv.diagonal[j]*b.contact[j];
                solved[i][j]=base[j]-alpha*inv.rank*weight*projection;
                response[i][j]=-alpha*inv.rank*weight;
                sumSolved+=b.contact[j]*solved[i][j];
                sumResponse+=b.contact[j]*response[i][j];
            }
            bodyRhs+=h_*h_*.25*b.link*contactV+h_*b.link*contactQ+alpha*sumSolved;
            schur+=alpha*sumResponse;
        }
        if (!(schur>0) || !std::isfinite(schur)) throw std::invalid_argument("invalid modal body Schur factor");
        const double bodyNext=bodyRhs/schur;
        bodyQ_+=h_*.5*(bodyV_+bodyNext); bodyV_=bodyNext;
        double energy=bodyMass_*bodyV_*bodyV_+bodyGround_*bodyQ_*bodyQ_;
        Sample result;
        for (int i=0;i<count_;++i) {
            auto& b=blocks_[i]; double contactQ=0,pickupQ=0;
            for (int j=0;j<b.n;++j) {
                const double next=solved[i][j]-response[i][j]*bodyNext;
                b.q[j]+=h_*.5*(b.v[j]+next); b.v[j]=next;
                if (!finite_between(b.q[j],-.1,.1) || !finite_between(next,-1000,1000))
                    throw std::invalid_argument("modal state exceeds bounds");
                energy+=b.mass[j]*next*next+b.ground[j]*b.q[j]*b.q[j];
                contactQ+=b.contact[j]*b.q[j]; pickupQ+=b.pickup[j]*b.q[j];
            }
            energy+=b.link*std::pow(contactQ-bodyQ_,2);
            const double obs=b.output?flux(b,pickupQ):pickupQ;
            const double voltage=(b.output?-1:b.sensitivity)*(obs-b.previousObservation)*rate_;
            if (!finite_between(voltage,-100,100)) throw std::invalid_argument("modal observation exceeds bounds");
            b.previousObservation=obs; result.voltage[i]=voltage; result.displacement[i]=pickupQ;
        }
        result.body=bodyQ_; result.energy=energy*.5;
        if (!finite_between(bodyQ_,-.1,.1) || !finite_between(bodyV_,-1000,1000)
            || !finite_between(result.energy,0,100)) throw std::invalid_argument("modal body/energy exceeds bounds");
        return result;
    }
};
} // namespace balag_modal

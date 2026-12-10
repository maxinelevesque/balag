// SPDX-License-Identifier: GPL-3.0-or-later
#include "tine_pair.hpp"
extern "C" int balag_tine_trace(double rate, const double* parameters,
    const double* controls, int frames, double* result) {
    if (!parameters || !controls || !result || frames<1 || frames>3840000) return 1;
    try {
        balag_mechanics::TineParameters p;
        double* fields[]={&p.frequency,&p.tineMass,&p.barMass,&p.barRatio,&p.coupling,
            &p.heldT60,&p.releasedT60,&p.barT60,&p.impulse,&p.hammerSeconds,
            &p.touchExponent,&p.flux,&p.gap,&p.offset};
        for (int i=0;i<14;++i) *fields[i]=parameters[i];
        balag_mechanics::TinePair pair(p,rate);
        for (int i=0;i<frames;++i) {
            const double* c=controls+4*i;
            if (!balag_mechanics::finite_between(c[0],0,4096) || c[0]!=std::floor(c[0])
                || !balag_mechanics::finite_between(c[2],0,1)
                || !balag_mechanics::finite_between(c[3],0,1)) return 2;
            const auto s=pair.step(int(c[0]),c[1],c[2]>=.5,c[3]>=.5);
            double* row=result+5*i;
            row[0]=s.voltage; row[1]=s.tine; row[2]=s.bar; row[3]=s.energy; row[4]=s.force;
        }
        return 0;
    } catch (...) { return 3; }
}

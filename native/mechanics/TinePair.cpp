// SPDX-License-Identifier: GPL-3.0-or-later
// Private raw qualification unit; registry/source22 integration follows evidence.
#include "SC_PlugIn.h"
#include "tine_pair.hpp"
#include <limits>
#include <new>
static InterfaceTable* ft;
struct BalagTinePair : public Unit {
    alignas(balag_mechanics::TinePair) unsigned char storage[sizeof(balag_mechanics::TinePair)];
    balag_mechanics::TinePair* model;
    bool failed;
};
static void next(BalagTinePair* unit, int count) {
    for (int i=0;i<count;++i) {
        if (!unit->failed) {
            try {
                const double strike=INRATE(0)==calc_FullRate?IN(0)[i]:IN0(0);
                if (!balag_mechanics::finite_between(strike,0,4096) || strike!=std::floor(strike))
                    throw std::invalid_argument("nonintegral strike counter");
                double c[3];
                for (int j=0;j<3;++j) {
                    c[j]=INRATE(j+1)==calc_FullRate?IN(j+1)[i]:IN0(j+1);
                    if (!balag_mechanics::finite_between(c[j],0,1))
                        throw std::invalid_argument("invalid performance control");
                }
                const auto s=unit->model->step(int(strike),c[0],c[1]>=.5,c[2]>=.5);
                OUT(0)[i]=s.voltage; OUT(1)[i]=s.tine; OUT(2)[i]=s.bar;
                OUT(3)[i]=s.energy; OUT(4)[i]=s.force;
            } catch (...) {
                unit->failed=true; Print("BALAG_MECHANICS_ERROR tine_pair_v1 failed\n");
            }
        }
        if (unit->failed) for (int j=0;j<5;++j)
            OUT(j)[i]=std::numeric_limits<float>::quiet_NaN();
    }
}
static void BalagTinePair_Ctor(BalagTinePair* unit) {
    unit->model=nullptr; unit->failed=false;
    try {
        balag_mechanics::TineParameters p;
        double* fields[]={&p.frequency,&p.tineMass,&p.barMass,&p.barRatio,&p.coupling,
            &p.heldT60,&p.releasedT60,&p.barT60,&p.impulse,&p.hammerSeconds,
            &p.touchExponent,&p.flux,&p.gap,&p.offset};
        for (int i=0;i<14;++i) *fields[i]=IN0(i+4);
        unit->model=new (unit->storage) balag_mechanics::TinePair(p,SAMPLERATE);
    } catch (...) {
        unit->failed=true; Print("BALAG_MECHANICS_ERROR tine_pair_v1 invalid configuration\n");
    }
    SETCALC(next);
    for (int j=0;j<5;++j) OUT0(j)=0;
}
PluginLoad(BalagTinePair) { ft=inTable; DefineSimpleUnit(BalagTinePair); }

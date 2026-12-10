// SPDX-License-Identifier: GPL-3.0-or-later
#include "SC_PlugIn.h"
#include "modal_bank.hpp"
#include <limits>
#include <new>
static InterfaceTable* ft;
struct BalagModalBank : public Unit {
    alignas(balag_modal::ModalBank) unsigned char storage[sizeof(balag_modal::ModalBank)];
    balag_modal::ModalBank* bank;
    int keys;
    bool failed;
};
static double input(BalagModalBank* unit, int channel, int sample) {
    return INRATE(channel)==calc_FullRate?IN(channel)[sample]:IN0(channel);
}
static void bankNext(BalagModalBank* unit,int samples) {
    for (int i=0;i<samples;++i) {
        if (!unit->failed) try {
            std::array<balag_modal::Controls,balag_modal::max_keys> keys{};
            double pedal=0;
            for (int k=0;k<unit->keys;++k) {
                const int at=5+65*unit->keys+4*k;
                const double strike=input(unit,at,i), touch=input(unit,at+1,i), down=input(unit,at+2,i), p=input(unit,at+3,i);
                if (!balag_mechanics::finite_between(strike,0,4096) || strike!=std::floor(strike)
                    || !balag_mechanics::finite_between(touch,0,1) || (down!=0 && down!=1)
                    || (p!=0 && p!=1) || (k && p!=pedal)) throw std::invalid_argument("invalid key controls");
                pedal=p; keys[k]={int(strike),touch,down==1};
            }
            const auto s=unit->bank->step(keys.data(),pedal==1);
            for (int k=0;k<32;++k) { OUT(k)[i]=s.voltage[k]; OUT(32+k)[i]=s.displacement[k]; }
            OUT(64)[i]=s.body; OUT(65)[i]=s.energy;
        } catch (...) {
            unit->failed=true; Print("BALAG_MECHANICS_ERROR modal_bank_v1 failed\n");
        }
        if (unit->failed) for (int c=0;c<66;++c) OUT(c)[i]=std::numeric_limits<float>::quiet_NaN();
    }
}
static void BalagModalBank_Ctor(BalagModalBank* unit) {
    unit->bank=nullptr; unit->failed=false; unit->keys=0;
    try {
        const double count=IN0(0);
        if (!balag_mechanics::finite_between(count,1,32) || count!=std::floor(count)
            || unit->mNumInputs!=static_cast<unsigned>(5+69*int(count)) || unit->mNumOutputs!=66)
            throw std::invalid_argument("invalid physical bank unit geometry");
        unit->keys=int(count);
        balag_modal::Body body{IN0(1),IN0(2),IN0(3),IN0(4)};
        std::array<double,32*65> packets{};
        for (int k=0;k<unit->keys;++k) for (int j=0;j<65;++j) packets[k*65+j]=IN0(5+65*k+j);
        unit->bank=new (unit->storage) balag_modal::ModalBank(packets.data(),unit->keys,body,SAMPLERATE);
    } catch (...) {
        unit->failed=true; Print("BALAG_MECHANICS_ERROR modal_bank_v1 invalid configuration\n");
    }
    SETCALC(bankNext); for (int c=0;c<66;++c) OUT0(c)=0;
}
PluginLoad(BalagModalBank) { ft=inTable; DefineSimpleUnit(BalagModalBank); }

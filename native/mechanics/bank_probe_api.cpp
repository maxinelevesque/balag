// SPDX-License-Identifier: GPL-3.0-or-later
#include "tine_bank.hpp"
extern "C" int balag_bank_trace(double rate,int count,const double* parameters,
    const double* bodyValues,const double* controls,int frames,double* result) {
    if (count<1 || count>32 || !parameters || !bodyValues || !controls || !result
        || frames<1 || frames>3840000) return 1;
    try {
        std::array<balag_mechanics::TineParameters,32> p;
        for (int k=0;k<count;++k) {
            double* fields[]={&p[k].frequency,&p[k].tineMass,&p[k].barMass,&p[k].barRatio,&p[k].coupling,
                &p[k].heldT60,&p[k].releasedT60,&p[k].barT60,&p[k].impulse,&p[k].hammerSeconds,
                &p[k].touchExponent,&p[k].flux,&p[k].gap,&p[k].offset};
            for (int j=0;j<14;++j) *fields[j]=parameters[14*k+j];
        }
        balag_mechanics::TineBank bank(p.data(),count,{bodyValues[0],bodyValues[1],bodyValues[2],bodyValues[3]},rate);
        for (int i=0;i<frames;++i) {
            std::array<balag_mechanics::KeyControls,32> keys{};
            double pedal=0;
            for (int k=0;k<count;++k) {
                const double* c=controls+(i*count+k)*4;
                if (!balag_mechanics::finite_between(c[0],0,4096) || c[0]!=std::floor(c[0])
                    || !balag_mechanics::finite_between(c[1],0,1) || (c[2]!=0 && c[2]!=1)
                    || (c[3]!=0 && c[3]!=1) || (k && c[3]!=pedal)) return 2;
                pedal=c[3]; keys[k]={int(c[0]),c[1],c[2]==1};
            }
            const auto s=bank.step(keys.data(),pedal==1);
            double* out=result+i*(2*count+2);
            for (int k=0;k<count;++k) { out[k]=s.voltage[k]; out[count+k]=s.displacement[k]; }
            out[2*count]=s.body; out[2*count+1]=s.energy;
        }
        return 0;
    } catch (...) { return 3; }
}

// C ABI for remote numerical qualification only; not a registered scsynth plugin.
#include "linear_mechanics.hpp"
extern "C" int balag_mechanics_trace(int n, double rate, const double* mass,
    const double* damping, const double* stiffness, const double* q0,
    const double* v0, const double* force, int frames, double* output) noexcept {
    if (!mass || !damping || !stiffness || !q0 || !v0 || !force || !output
        || n<1 || n>balag_mechanics::maximum_coordinates || frames<1 || frames>768000)
        return 1;
    try {
        const balag_mechanics::LinearMechanics system(n,rate,mass,damping,stiffness);
        balag_mechanics::Vector q{},v{};
        for (int i=0; i<n; ++i) { q[i]=q0[i]; v[i]=v0[i]; }
        for (int frame=0; frame<frames; ++frame) {
            system.step(q,v,force+frame*n);
            for (int i=0; i<n; ++i) {
                output[frame*2*n+i]=q[i]; output[frame*2*n+n+i]=v[i];
            }
        }
        return 0;
    } catch (...) { return 2; }
}

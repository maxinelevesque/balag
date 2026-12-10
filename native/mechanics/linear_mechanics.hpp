// Reduced fixed-coefficient mechanical kernel; no audio/plugin integration yet.
// Implicit midpoint, Cholesky factors, at most eight effective coordinates.
#pragma once
#include <array>
#include <cmath>
#include <stdexcept>

namespace balag_mechanics {
constexpr int maximum_coordinates = 8;
using Vector = std::array<double, maximum_coordinates>;
using Matrix = std::array<Vector, maximum_coordinates>;

inline bool finite_between(double x, double low, double high) {
    return std::isfinite(x) && low <= x && x <= high;
}

class LinearMechanics {
    int n_;
    double h_;
    Vector mass_{}, damping_{};
    Matrix stiffness_{}, lower_{};
public:
    LinearMechanics(int n, double rate, const double* mass, const double* damping,
                    const double* stiffness) : n_(n), h_(1.0 / rate) {
        if (n < 1 || n > maximum_coordinates || !finite_between(rate,8000,384000))
            throw std::invalid_argument("invalid mechanics geometry/rate");
        for (int i=0; i<n_; ++i) {
            if (!finite_between(mass[i],1e-6,1000) || !finite_between(damping[i],0,1e12))
                throw std::invalid_argument("invalid mechanics mass/damping");
            mass_[i]=mass[i]; damping_[i]=damping[i];
            for (int j=0; j<n_; ++j) {
                const double k=stiffness[i*n_+j];
                if (!finite_between(k,-1e12,1e16) || k!=stiffness[j*n_+i])
                    throw std::invalid_argument("invalid mechanics reciprocal stiffness");
                stiffness_[i][j]=k;
            }
            // A passive ground/coupling graph is diagonally dominant with
            // nonpositive off-diagonals. The source/reference constructs it so.
            double row=0;
            for (int j=0; j<n_; ++j) {
                if (j!=i && stiffness_[i][j]>0)
                    throw std::invalid_argument("nonpassive mechanics coupling");
                row+=stiffness_[i][j];
            }
            if (row < -1e-12*std::abs(stiffness_[i][i]))
                throw std::invalid_argument("negative mechanics ground spring");
        }
        for (int i=0; i<n_; ++i) for (int j=0; j<=i; ++j) {
            double a=h_*h_*.25*stiffness_[i][j];
            if (i==j) a+=mass_[i]+h_*.5*damping_[i];
            for (int k=0; k<j; ++k) a-=lower_[i][k]*lower_[j][k];
            if (i==j) {
                if (!(a>0) || !std::isfinite(a))
                    throw std::invalid_argument("nonpositive mechanics midpoint factor");
                lower_[i][j]=std::sqrt(a);
            } else lower_[i][j]=a/lower_[j][j];
        }
    }

    void step(Vector& q, Vector& v, const double* force) const {
        Vector rhs{}, y{}, next{};
        for (int i=0; i<n_; ++i) {
            if (!finite_between(q[i],-1e6,1e6) || !finite_between(v[i],-1e9,1e9)
                || !finite_between(force[i],-1e6,1e6))
                throw std::invalid_argument("mechanics state/force exceeds bounds");
            double kq=0, kv=0;
            for (int j=0; j<n_; ++j) {
                kq+=stiffness_[i][j]*q[j]; kv+=stiffness_[i][j]*v[j];
            }
            rhs[i]=(mass_[i]-h_*.5*damping_[i])*v[i]-h_*h_*.25*kv-h_*kq+h_*force[i];
        }
        for (int i=0; i<n_; ++i) {
            double a=rhs[i];
            for (int j=0; j<i; ++j) a-=lower_[i][j]*y[j];
            y[i]=a/lower_[i][i];
        }
        for (int i=n_-1; i>=0; --i) {
            double a=y[i];
            for (int j=i+1; j<n_; ++j) a-=lower_[j][i]*next[j];
            next[i]=a/lower_[i][i];
        }
        for (int i=0; i<n_; ++i) {
            const double coordinate=q[i]+h_*.5*(v[i]+next[i]);
            if (!finite_between(coordinate,-1e6,1e6) || !finite_between(next[i],-1e9,1e9))
                throw std::invalid_argument("mechanics result exceeds bounds");
            q[i]=coordinate; v[i]=next[i];
        }
    }
};
} // namespace balag_mechanics

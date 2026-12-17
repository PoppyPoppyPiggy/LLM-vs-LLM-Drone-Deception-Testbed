#include "LogDistanceNakagami.h"

#include <cmath>

namespace twin {

using namespace omnetpp;
using namespace inet;

Define_Module(LogDistanceNakagami);

void LogDistanceNakagami::initialize(int stage)
{
    PathLossBase::initialize(stage);
    if (stage == INITSTAGE_LOCAL) {
        referenceLossDb = par("referenceLoss");
        referenceDistance = par("referenceDistance");
        alpha = par("alpha");
        shapeFactor = par("shapeFactor");
        if (referenceDistance <= 0 || alpha <= 0)
            throw cRuntimeError("LogDistanceNakagami: referenceDistance and alpha must be positive");
    }
}

std::ostream& LogDistanceNakagami::printToStream(std::ostream& stream, int level, int evFlags) const
{
    stream << "LogDistanceNakagami";
    if (level <= PRINT_LEVEL_TRACE)
        stream << EV_FIELD(referenceLossDb) << EV_FIELD(referenceDistance) << EV_FIELD(alpha) << EV_FIELD(shapeFactor);
    return stream;
}

double LogDistanceNakagami::meanPathLoss(double distance) const
{
    double d = std::max(distance, referenceDistance);
    double lossDb = referenceLossDb + 10.0 * alpha * std::log10(d / referenceDistance);
    return std::pow(10.0, -lossDb / 10.0);
}

double LogDistanceNakagami::computePathLoss(mps propagationSpeed, Hz frequency, m distance) const
{
    double mean = meanPathLoss(distance.get());
    if (shapeFactor <= 0)
        return mean;
    // Nakagami-m power gain: Gamma(m, mean / m); scaled like INET's NakagamiFading for numerical range
    return gamma_d(shapeFactor, mean / 1000.0 / shapeFactor) * 1000.0;
}

m LogDistanceNakagami::computeRange(mps propagationSpeed, Hz frequency, double loss) const
{
    // distance at which the mean loss equals `loss` (used by the medium's range limits)
    double lossDb = -10.0 * std::log10(loss);
    return m(referenceDistance * std::pow(10.0, (lossDb - referenceLossDb) / (10.0 * alpha)));
}

}  // namespace twin

// Log-distance path loss with Nakagami-m small-scale fading, in the form the measurement reports it:
//   PL(d) [dB] = PL(d0) + 10 * alpha * log10(d / d0),  received power ~ Gamma(m, mean / m)
// The drone mesh uses Yanmaz, Kuschnig, Bettstetter (IEEE INFOCOM 2013, doi 10.1109/infcom.2013.6566747):
// 802.11a channel 48, air-to-air, PL(1 m) = 46.4 dB, alpha = 2.03, m = 4.05 when hovering. The model is stated by
// its reference loss, not by a wavelength, so it does not depend on the carrier the INET band places the channel at.
#ifndef TWIN_LOGDISTANCENAKAGAMI_H
#define TWIN_LOGDISTANCENAKAGAMI_H

#include "inet/physicallayer/wireless/common/base/packetlevel/PathLossBase.h"

namespace twin {

class LogDistanceNakagami : public inet::physicallayer::PathLossBase
{
  protected:
    double referenceLossDb = 46.4;
    double referenceDistance = 1;
    double alpha = 2.03;
    double shapeFactor = 4.05;   // <= 0: no fading (mean path loss only)

    virtual void initialize(int stage) override;

  public:
    /** Mean path loss as a power fraction (< 1), no fading draw. */
    double meanPathLoss(double distance) const;
    double getShapeFactor() const { return shapeFactor; }
    virtual std::ostream& printToStream(std::ostream& stream, int level, int evFlags = 0) const override;
    virtual double computePathLoss(inet::mps propagationSpeed, inet::Hz frequency, inet::m distance) const override;
    virtual inet::m computeRange(inet::mps propagationSpeed, inet::Hz frequency, double loss) const override;
};

}  // namespace twin

#endif

#pragma once

#include "OpenRivalsRates.h"

struct OpenRivalsRewardRates
{
    double experience, drops, spi;

    OpenRivalsRewardRates()
        : experience(OpenRivalsRate("OPENRIVALS_XP_RATE", 1000.0)),
          drops(OpenRivalsRate("OPENRIVALS_DROP_RATE", 1000.0)),
          spi(OpenRivalsRate("OPENRIVALS_SPI_RATE", 1000.0))
    {}
};

inline const OpenRivalsRewardRates &OpenRivalsRewards()
{
    static const OpenRivalsRewardRates rates;
    return rates;
}

inline float OpenRivalsExperienceRate(float nativeRate)
{
    return static_cast<float>(nativeRate * OpenRivalsRewards().experience);
}

inline int OpenRivalsDropThreshold(int probability, float nativeBonus, double multiplier)
{
    const double nativeThreshold = probability + std::trunc(static_cast<double>(probability * nativeBonus));
    const double scaled = nativeThreshold * multiplier;
    if (scaled <= 0.0) return 0;
    if (scaled >= 1000000.0) return 1000000;
    return static_cast<int>(scaled);
}

inline int OpenRivalsSpiAmount(int amount, float nativeRate, double multiplier, int maximum)
{
    const double scaled = static_cast<double>(amount * nativeRate) * multiplier;
    if (scaled >= maximum) return maximum;
    return scaled < 1.0 ? 1 : static_cast<int>(scaled);
}

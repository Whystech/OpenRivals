#pragma once

#include "OpenRivalsRates.h"

inline unsigned long OpenRivalsNpcRespawnDelay(unsigned long delay)
{
    static const double rate = OpenRivalsRate("OPENRIVALS_NPC_RESPAWN", 20.0);
    if (!delay) return 0;
    const unsigned long scaled = static_cast<unsigned long>(delay / rate);
    return scaled ? scaled : 1;
}

inline int OpenRivalsNpcPopulationLimit(int original, int maximum)
{
    const double rate = OpenRivalsRate("OPENRIVALS_NPC_POPULATION", 50.0);
    if (rate == 1.0 || original <= 0) return original;
    const double scaled = std::ceil(original * rate);
    return scaled > maximum ? maximum : static_cast<int>(scaled);
}

inline int OpenRivalsNpcRegionLimit(int original, int allocated, int baseline, bool boss)
{
    if (boss) return original;
    return static_cast<int>(std::ceil(original * static_cast<double>(allocated) / (baseline > 0 ? baseline : 1)));
}

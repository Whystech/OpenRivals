#pragma once

#include <cstdlib>
#include <cmath>
#include <stdexcept>
#include <string>

inline double OpenRivalsNpcRate(const char *name, double maximum)
{
    const char *value = std::getenv(name);
    if (!value) return 1.0;
    char *end = NULL;
    const double rate = std::strtod(value, &end);
    if (end == value || *end != '\0' || !std::isfinite(rate) || rate < 0.1 || rate > maximum)
        throw std::runtime_error(std::string("Invalid OpenRivals NPC setting: ") + name);
    return rate;
}

inline unsigned long OpenRivalsNpcRespawnDelay(unsigned long delay)
{
    static const double rate = OpenRivalsNpcRate("OPENRIVALS_NPC_RESPAWN", 20.0);
    if (!delay) return 0;
    const unsigned long scaled = static_cast<unsigned long>(delay / rate);
    return scaled ? scaled : 1;
}

inline int OpenRivalsNpcPopulationLimit(int original, int maximum)
{
    const double rate = OpenRivalsNpcRate("OPENRIVALS_NPC_POPULATION", 50.0);
    if (rate == 1.0 || original <= 0) return original;
    const double scaled = std::ceil(original * rate);
    return scaled > maximum ? maximum : static_cast<int>(scaled);
}

inline int OpenRivalsNpcRegionLimit(int original, int allocated, int baseline, bool boss)
{
    if (boss) return original;
    return static_cast<int>(std::ceil(original * static_cast<double>(allocated) / (baseline > 0 ? baseline : 1)));
}

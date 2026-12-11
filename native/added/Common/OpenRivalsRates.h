#pragma once

#include <cstdlib>
#include <cmath>
#include <stdexcept>
#include <string>

inline double OpenRivalsRate(const char *name, double maximum)
{
    const char *value = std::getenv(name);
    if (!value) return 1.0;
    char *end = NULL;
    const double rate = std::strtod(value, &end);
    if (end == value || *end != '\0' || !std::isfinite(rate) || rate < 0.1 || rate > maximum)
        throw std::runtime_error(std::string("Invalid OpenRivals multiplier: ") + name);
    return rate;
}

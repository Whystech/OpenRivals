#pragma once

#include <limits.h>
#include <stdio.h>

template <class Item, class Lookup, size_t Lines, size_t Width>
inline bool OpenRivalsMembershipTooltip(
    const Item &item, int &index, char (&lines)[Lines][Width], Lookup lookup)
{
    if (item.Kind != 20 || (item.ItemAttribute & 0x00020000) == 0)
        return false;
    if (index < 0 || static_cast<size_t>(index) >= Lines)
        return true;

    _snprintf_s(lines[index++], Width, _TRUNCATE, "Membership: %d days", item.Time);
    for (size_t slot = 0; slot < 8 && static_cast<size_t>(index) < Lines; ++slot)
    {
        const int count = item.ArrDestParameter[slot];
        const double value = item.ArrParameterValue[slot];
        if (count == 0 && value == 0)
            continue;
        if (count <= 0 || !(value > 0 && value <= INT_MAX)
            || value != static_cast<int>(value))
        {
            _snprintf_s(lines[index++], Width, _TRUNCATE,
                "Invalid membership reward in slot %u", static_cast<unsigned int>(slot + 1));
            continue;
        }
        const int number = static_cast<int>(value);
        const Item *reward = lookup(number);
        if (reward)
            _snprintf_s(lines[index++], Width, _TRUNCATE,
                "Includes: %d x %.39s", count, reward->ItemName);
        else
            _snprintf_s(lines[index++], Width, _TRUNCATE,
                "Includes: %d x item #%d (unavailable)", count, number);
    }
    return true;
}

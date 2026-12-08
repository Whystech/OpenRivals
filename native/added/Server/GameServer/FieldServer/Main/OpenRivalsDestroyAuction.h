#pragma once
#include <cerrno>
#include <cstdlib>
#include <stdexcept>
#include <string>

struct OpenRivalsDestroyAuctionSettings
{
    static int Read(const char* name, int fallback, int low, int high)
    {
        const char* text = std::getenv(name);
        if (!text) return fallback;
        char* end = NULL;
        errno = 0;
        long value = std::strtol(text, &end, 10);
        if (errno || end == text || *end || value < low || value > high)
            throw std::runtime_error(std::string("Invalid destruction-auction setting: ") + name);
        return static_cast<int>(value);
    }

    int enabled, intervalHours, durationMinutes, equipmentEnchant, supportEnchant;
    int selectionPercent, requireChip, claimHours, startOnBoot;

    OpenRivalsDestroyAuctionSettings()
    {
        enabled = Read("OPENRIVALS_AUCTION_ENABLED", 1, 0, 1);
        intervalHours = Read("OPENRIVALS_AUCTION_INTERVAL_HOURS", 3, 1, 24);
        durationMinutes = Read("OPENRIVALS_AUCTION_DURATION_MINUTES", 60, 1, 1440);
        equipmentEnchant = Read("OPENRIVALS_AUCTION_EQUIPMENT_ENCHANT", 10, 0, 40);
        supportEnchant = Read("OPENRIVALS_AUCTION_SUPPORT_ENCHANT", 3, 0, 40);
        selectionPercent = Read("OPENRIVALS_AUCTION_SELECTION_PERCENT", 50, 0, 100);
        requireChip = Read("OPENRIVALS_AUCTION_REQUIRE_CHIP", 1, 0, 1);
        claimHours = Read("OPENRIVALS_AUCTION_CLAIM_HOURS", 24, 1, 24);
        startOnBoot = Read("OPENRIVALS_AUCTION_START_ON_BOOT", 0, 0, 1);
        if (24 % intervalHours || durationMinutes > intervalHours * 60)
            throw std::runtime_error("Invalid destruction-auction schedule.");
    }
};

inline const OpenRivalsDestroyAuctionSettings& OpenRivalsAuction()
{
    static const OpenRivalsDestroyAuctionSettings settings;
    return settings;
}

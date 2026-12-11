#include "..\source\Common\OpenRivalsRewardRates.h"
#include "..\source\Common\OpenRivalsNpcRates.h"
#include <assert.h>
#include <stdio.h>

int main()
{
    _putenv_s("OPENRIVALS_XP_RATE", "");
    _putenv_s("OPENRIVALS_DROP_RATE", "");
    _putenv_s("OPENRIVALS_SPI_RATE", "");
    const OpenRivalsRewardRates defaults;
    assert(defaults.experience == 1 && defaults.drops == 1 && defaults.spi == 1);
    for (const char *invalid : {"nan", "inf", "0", "-2", "1001", "2oops"})
    {
        _putenv_s("OPENRIVALS_XP_RATE", invalid);
        bool rejected = false;
        try { const OpenRivalsRewardRates bad; }
        catch (const std::runtime_error &) { rejected = true; }
        assert(rejected);
    }
    _putenv_s("OPENRIVALS_XP_RATE", "2");
    _putenv_s("OPENRIVALS_DROP_RATE", "3");
    _putenv_s("OPENRIVALS_SPI_RATE", "4");
    assert(100.0 * OpenRivalsExperienceRate(1.0f) == 200.0);
    assert(100.0 * OpenRivalsExperienceRate(1.25f) == 250.0);
    assert(OpenRivalsRewards().drops == 3 && OpenRivalsRewards().spi == 4);
    assert(OpenRivalsDropThreshold(100000, 0.0f, 1.0) == 100000);
    assert(OpenRivalsDropThreshold(100000, 0.25f, 2.0) == 250000);
    assert(OpenRivalsDropThreshold(100000, 0.0f, 0.1) == 10000);
    assert(OpenRivalsDropThreshold(1000000, 1000.0f, 1000.0) == 1000000);
    assert(OpenRivalsDropThreshold(0, 0.0f, 1000.0) == 0);
    assert(OpenRivalsSpiAmount(100, 1.25f, 2.0, 2000000000) == 250);
    assert(OpenRivalsSpiAmount(100, 1.0f, 0.1, 2000000000) == 10);
    assert(OpenRivalsSpiAmount(1, 1.0f, 0.1, 2000000000) == 1);
    assert(OpenRivalsSpiAmount(2000000000, 1.0f, 1000.0, 2000000000) == 2000000000);
    assert(OpenRivalsSpiAmount(10000, 1.3f, 1.0, 2000000000) == 13000);
    _putenv_s("OPENRIVALS_NPC_POPULATION", "50");
    _putenv_s("OPENRIVALS_NPC_RESPAWN", "4");
    assert(OpenRivalsNpcPopulationLimit(100, 4800) == 4800);
    assert(OpenRivalsNpcRespawnDelay(1000) == 250);
    puts("Native XP/SPI scaling, Happy Hour stacking, drop thresholds, limits and NPC compatibility passed.");
}

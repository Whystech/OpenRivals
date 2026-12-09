#include "..\source\Common\OpenRivalsMembershipTooltip.h"
#include <assert.h>
#include <limits>
#include <string.h>

struct TestItem
{
    int Kind, ItemAttribute, Time;
    short ArrDestParameter[8];
    float ArrParameterValue[8];
    char ItemName[40];
};

int main()
{
    TestItem reward = {};
    strcpy_s(reward.ItemName, "Power Levelling Set");
    const auto lookup = [&](int number) -> const TestItem * {
        return number == 7004790 ? &reward : NULL;
    };
    TestItem item = {};
    item.Kind = 20;
    item.Time = 30;
    item.ArrDestParameter[0] = 1;
    item.ArrParameterValue[0] = 7004790;
    char lines[24][140] = {};
    int index = 2;
    assert(!OpenRivalsMembershipTooltip(item, index, lines, lookup));
    assert(index == 2 && !lines[2][0]);
    item.ItemAttribute = 0x00020000;
    item.Kind = 26;
    assert(!OpenRivalsMembershipTooltip(item, index, lines, lookup));
    item.Kind = 20;
    for (int count = 1; count <= 3; ++count)
    {
        index = 0;
        item.ArrDestParameter[0] = static_cast<short>(count);
        assert(OpenRivalsMembershipTooltip(item, index, lines, lookup));
        char expected[140];
        sprintf_s(expected, "Includes: %d x Power Levelling Set", count);
        assert(index == 2 && strcmp(lines[0], "Membership: 30 days") == 0);
        assert(strcmp(lines[1], expected) == 0);
    }
    index = 0;
    item.ArrParameterValue[0] = 7004800;
    OpenRivalsMembershipTooltip(item, index, lines, lookup);
    assert(strcmp(lines[1], "Includes: 3 x item #7004800 (unavailable)") == 0);
    index = 0;
    item.ArrParameterValue[0] = std::numeric_limits<float>::quiet_NaN();
    OpenRivalsMembershipTooltip(item, index, lines, lookup);
    assert(strstr(lines[1], "Invalid membership reward") != NULL);
    item.ArrParameterValue[0] = 0;
    item.ArrDestParameter[0] = 0;
    index = 0;
    OpenRivalsMembershipTooltip(item, index, lines, lookup);
    assert(index == 1);
    struct Bounded { char lines[2][16]; char guard[8]; } bounded;
    memset(&bounded, 'z', sizeof(bounded));
    index = 1;
    OpenRivalsMembershipTooltip(item, index, bounded.lines, lookup);
    assert(index == 2 && bounded.lines[1][15] == '\0');
    assert(memcmp(bounded.guard, "zzzzzzzz", 8) == 0);
    puts("Membership rewards, ordinary item gating and bounded tooltip rendering passed.");
}

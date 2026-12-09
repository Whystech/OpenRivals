#include "..\source\Common\OpenRivalsMapMonitor.h"
#include <assert.h>
#include <limits>
#include <vector>
#include <stdio.h>

static void CheckSnapshot(unsigned int total, uint16_t status = 0)
{
    OpenRivalsMapMonitorHeader snapshot = {};
    snapshot.snapshot_id = 0x12345678;
    snapshot.map_id = 3003;
    snapshot.channel = 3;
    snapshot.world_width = 20480.0f;
    snapshot.world_height = 10240.0f;
    snapshot.total_monsters = static_cast<uint16_t>(total);
    snapshot.status = status;
    snapshot.player_x = std::numeric_limits<float>::quiet_NaN();
    snapshot.player_z = snapshot.player_x;
    std::vector<OpenRivalsMapMonitorMonster> monsters(total);
    for (unsigned int i = 0; i < total; ++i)
    {
        monsters[i].runtime_index = static_cast<uint16_t>(i);
        monsters[i].kind = 0x12340000 + i;
        monsters[i].x = static_cast<float>(i % 100);
        monsters[i].z = 40.0f;
    }
    unsigned int offset = 0, packets = 0;
    do
    {
        char packet[OPENRIVALS_MAP_MONITOR_PACKET_LIMIT + 1];
        memset(packet, 0x5a, sizeof(packet));
        size_t size = OpenRivalsMapMonitorWriteChunk(packet, snapshot,
            total ? &monsters[0] : NULL, static_cast<uint16_t>(offset));
        assert(size >= 34 && size <= 1492);
        assert(static_cast<unsigned char>(packet[size]) == 0x5a);
        assert(static_cast<unsigned char>(packet[0]) == 0xf1);
        assert(static_cast<unsigned char>(packet[1]) == 0xa3);
        OpenRivalsMapMonitorHeader header;
        memcpy(&header, packet + 2, sizeof(header));
        assert(header.snapshot_id == snapshot.snapshot_id && header.map_id == 3003);
        assert(header.channel == 3 && header.total_monsters == total);
        assert(header.world_width == 20480.0f && header.world_height == 10240.0f);
        assert(header.player_x != header.player_x && header.player_z != header.player_z);
        assert(header.offset == offset && header.status == status);
        assert(header.count <= 104 && size == 34u + header.count * 14u);
        assert(!total || header.count);
        if (header.count)
            assert(memcmp(packet + 34, &monsters[offset], header.count * 14) == 0);
        offset += header.count;
        ++packets;
    } while (offset < total);
    assert(offset == total);
    assert(packets == (total ? (total + 103) / 104 : 1));
}

int main()
{
    for (unsigned int total : {0u, 1u, 33u, 34u, 65535u})
    {
        std::vector<OpenRivalsMapMonitorEntity> entities(total);
        for (unsigned int i = 0; i < total; ++i)
        {
            entities[i] = {};
            entities[i].runtime_index = i + 1;
            entities[i].kind = i % 2 ? 2000100 : 0;
            entities[i].hp = 75;
            entities[i].max_hp = 100;
            strcpy_s(entities[i].name, "Fixture");
        }
        OpenRivalsMapMonitorHeader snapshot = {};
        snapshot.total_monsters = static_cast<uint16_t>(total);
        unsigned int offset = 0, packets = 0;
        do
        {
            char packet[1493];
            memset(packet, 0x5a, sizeof(packet));
            const size_t size = OpenRivalsMapMonitorWriteEntities(packet, snapshot,
                total ? &entities[0] : NULL, static_cast<uint16_t>(offset));
            OpenRivalsMapMonitorHeader header;
            memcpy(&header, packet + 2, sizeof(header));
            assert(size == 34u + header.count * 44u && size <= 1492);
            assert(static_cast<unsigned char>(packet[size]) == 0x5a);
            assert(static_cast<unsigned char>(packet[0]) == 0xf5);
            assert(header.count <= 33 && header.offset == offset);
            if (header.count)
                assert(memcmp(packet + 34, &entities[offset], header.count * 44u) == 0);
            offset += header.count;
            packets++;
        } while (offset < total);
        assert(offset == total && packets == (total ? (total + 32) / 33 : 1));
    }
    CheckSnapshot(0);
    CheckSnapshot(1);
    CheckSnapshot(104);
    CheckSnapshot(105);
    CheckSnapshot(1472);
    CheckSnapshot(65535);
    CheckSnapshot(0, OPENRIVALS_MAP_MONITOR_CHARACTER_UNAVAILABLE);
    CheckSnapshot(0, OPENRIVALS_MAP_MONITOR_MAP_UNAVAILABLE);
    CheckSnapshot(0, OPENRIVALS_MAP_MONITOR_INVALID_REQUEST);
    OpenRivalsMapMonitorHeader header = {};
    char packet[1492];
    assert(OpenRivalsMapMonitorWriteChunk(packet, header, NULL, 1) == 0);
    header.total_monsters = 1;
    assert(OpenRivalsMapMonitorWriteChunk(packet, header, NULL, 0) == 0);
    puts("Native map monitor layout/chunk tests passed.");
}

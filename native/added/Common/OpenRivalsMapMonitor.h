#ifndef OPENRIVALS_MAP_MONITOR_H
#define OPENRIVALS_MAP_MONITOR_H

#include <stdint.h>
#include <stddef.h>
#include <string.h>

// Monitor TCP messages, after the normal T_FM_CONNECT handshake. All fields are
// little-endian; Windows native floats are IEEE-754 binary32.
// map_id == 0 follows the online character's actual channel; otherwise map_id
// and channel select a manual view, even if character_uid is zero/offline.
// Missing/off-map player coordinates are quiet NaNs. Extents are X/Z tile
// counts * SIZE_MAP_TILE_SIZE. Status values are defined below.
// Replies share snapshot metadata, with contiguous offsets and up to 104
// records (1490 bytes including type). Empty/error snapshots send one header.
// Requires ST_MONITOR_SERVER and CheckAllowedToolIP; no gameplay state writes.
enum
{
    T_FM_OPENRIVALS_MAP_SNAPSHOT = 0xA3F0,
    T_FM_OPENRIVALS_MAP_SNAPSHOT_OK = 0xA3F1,
    T_FM_OPENRIVALS_MAP_ENTITIES = 0xA3F4,
    T_FM_OPENRIVALS_MAP_ENTITIES_OK = 0xA3F5,
    OPENRIVALS_MAP_MONITOR_PACKET_LIMIT = 1492,
    OPENRIVALS_MAP_MONITOR_OK = 0,
    OPENRIVALS_MAP_MONITOR_CHARACTER_UNAVAILABLE = 1,
    OPENRIVALS_MAP_MONITOR_MAP_UNAVAILABLE = 2,
    OPENRIVALS_MAP_MONITOR_INVALID_REQUEST = 3
};

#pragma pack(push, 1)
struct OpenRivalsMapMonitorRequest
{
    uint32_t character_uid;
    uint16_t map_id;
    uint16_t channel;
};

struct OpenRivalsMapMonitorHeader
{
    uint32_t snapshot_id;
    uint16_t map_id;
    uint16_t channel;
    float world_width;
    float world_height;
    uint16_t total_monsters;
    uint16_t offset;
    uint16_t count;
    uint16_t status;
    float player_x;
    float player_z;
};

struct OpenRivalsMapMonitorMonster
{
    uint16_t runtime_index;
    uint32_t kind;
    float x;
    float z;
};
struct OpenRivalsMapMonitorEntity
{
    uint32_t runtime_index;
    uint32_t kind;
    float x;
    float z;
    float hp;
    float max_hp;
    char name[20];
};
#pragma pack(pop)

static_assert(sizeof(OpenRivalsMapMonitorRequest) == 8, "map request layout");
static_assert(sizeof(OpenRivalsMapMonitorHeader) == 32, "map reply layout");
static_assert(sizeof(OpenRivalsMapMonitorMonster) == 14, "map monster layout");
static_assert(sizeof(OpenRivalsMapMonitorEntity) == 44, "map entity layout");
static_assert(offsetof(OpenRivalsMapMonitorHeader, player_x) == 24, "player layout");
static_assert(offsetof(OpenRivalsMapMonitorMonster, kind) == 2, "kind layout");

enum
{
    OPENRIVALS_MAP_MONITOR_CHUNK_MONSTERS =
        (OPENRIVALS_MAP_MONITOR_PACKET_LIMIT - 2 - sizeof(OpenRivalsMapMonitorHeader))
        / sizeof(OpenRivalsMapMonitorMonster)
};

// The caller queues the returned bytes only after releasing all world locks.
inline size_t OpenRivalsMapMonitorWriteChunk(
    char *packet, const OpenRivalsMapMonitorHeader &snapshot,
    const OpenRivalsMapMonitorMonster *monsters, uint16_t offset)
{
    if (offset > snapshot.total_monsters || (snapshot.total_monsters && !monsters))
        return 0;
    OpenRivalsMapMonitorHeader header = snapshot;
    header.offset = offset;
    const unsigned int remaining = header.total_monsters - offset;
    header.count = static_cast<uint16_t>(remaining < OPENRIVALS_MAP_MONITOR_CHUNK_MONSTERS
        ? remaining : OPENRIVALS_MAP_MONITOR_CHUNK_MONSTERS);
    const uint16_t type = T_FM_OPENRIVALS_MAP_SNAPSHOT_OK;
    memcpy(packet, &type, sizeof(type));
    memcpy(packet + sizeof(type), &header, sizeof(header));
    const size_t records_size = header.count * sizeof(OpenRivalsMapMonitorMonster);
    if (records_size)
        memcpy(packet + sizeof(type) + sizeof(header), monsters + offset, records_size);
    return sizeof(type) + sizeof(header) + records_size;
}

inline size_t OpenRivalsMapMonitorWriteEntities(
    char *packet, const OpenRivalsMapMonitorHeader &snapshot,
    const OpenRivalsMapMonitorEntity *entities, uint16_t offset)
{
    if (offset > snapshot.total_monsters || (snapshot.total_monsters && !entities))
        return 0;
    OpenRivalsMapMonitorHeader header = snapshot;
    header.offset = offset;
    const unsigned int capacity =
        (OPENRIVALS_MAP_MONITOR_PACKET_LIMIT - 2 - sizeof(header)) / sizeof(*entities);
    const unsigned int remaining = header.total_monsters - offset;
    header.count = static_cast<uint16_t>(remaining < capacity ? remaining : capacity);
    const uint16_t type = T_FM_OPENRIVALS_MAP_ENTITIES_OK;
    memcpy(packet, &type, sizeof(type));
    memcpy(packet + sizeof(type), &header, sizeof(header));
    const size_t records_size = header.count * sizeof(*entities);
    if (records_size)
        memcpy(packet + sizeof(type) + sizeof(header), entities + offset, records_size);
    return sizeof(type) + sizeof(header) + records_size;
}

#endif

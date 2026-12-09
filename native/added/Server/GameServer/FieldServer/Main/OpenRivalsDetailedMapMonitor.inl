uint16_t openRivalsRequestType = 0;
if (nBytesUsed >= 2)
    memcpy(&openRivalsRequestType, pPacket + nBytesUsed - 2, 2);
if (openRivalsRequestType == T_FM_OPENRIVALS_MAP_ENTITIES)
{
    if (m_PeerSocketType != ST_MONITOR_SERVER
        || !g_pFieldGlobal->CheckAllowedToolIP(this->GetPeerIP()))
        return RES_RETURN_FALSE;
    static volatile LONG nextEntitySnapshot = 0;
    OpenRivalsMapMonitorHeader snapshot = {};
    snapshot.snapshot_id = static_cast<uint32_t>(InterlockedIncrement(&nextEntitySnapshot));
    snapshot.player_x = std::numeric_limits<float>::quiet_NaN();
    snapshot.player_z = snapshot.player_x;
    OpenRivalsMapMonitorRequest request = {};
    std::vector<OpenRivalsMapMonitorEntity> entities;
    struct PilotSample
    {
        MAP_CHANNEL_INDEX map;
        OpenRivalsMapMonitorEntity entity;
    };
    std::vector<PilotSample> pilots;
    if (nLength - nBytesUsed != sizeof(request))
    {
        snapshot.status = OPENRIVALS_MAP_MONITOR_INVALID_REQUEST;
        nBytesUsed = nLength;
    }
    else
    {
        memcpy(&request, pPacket + nBytesUsed, sizeof(request));
        nBytesUsed += sizeof(request);
        snapshot.map_id = request.map_id;
        snapshot.channel = request.channel;
        {
            mt_auto_lock characterLock(&ms_pFieldIOCP->m_mapCharacterUniqueNumber);
            for (mtmapUID2FieldIOCPSocket::iterator it = ms_pFieldIOCP->m_mapCharacterUniqueNumber.begin();
                it != ms_pFieldIOCP->m_mapCharacterUniqueNumber.end(); ++it)
            {
                CFieldIOCPSocket *pilot = it->second;
                if (!pilot || !pilot->IsValidCharacter(FALSE)
                    || pilot->m_character.CharacterUniqueNumber != it->first
                    || !pilot->m_character.MapChannelIndex.MapIndex)
                    continue;
                PilotSample sample = {};
                sample.map = pilot->m_character.MapChannelIndex;
                sample.entity.runtime_index = it->first;
                sample.entity.x = pilot->m_character.PositionVector.x;
                sample.entity.z = pilot->m_character.PositionVector.z;
                sample.entity.hp = pilot->m_character.CurrentHP;
                sample.entity.max_hp = pilot->GetCharacterTotalHP();
                memcpy(sample.entity.name, pilot->m_character.CharacterName, sizeof(sample.entity.name) - 1);
                if (!_finite(sample.entity.x) || !_finite(sample.entity.z)
                    || !_finite(sample.entity.hp) || !_finite(sample.entity.max_hp)
                    || sample.entity.hp < 0 || sample.entity.max_hp <= 0)
                    continue;
                pilots.push_back(sample);
            }
        }
        const PilotSample *leader = NULL;
        for (size_t i = 0; i < pilots.size(); ++i)
        {
            if (!leader || pilots[i].entity.runtime_index == request.character_uid)
                leader = &pilots[i];
            if (pilots[i].entity.runtime_index == request.character_uid)
                break;
        }
        if (!request.map_id)
        {
            if (!leader)
                snapshot.status = OPENRIVALS_MAP_MONITOR_CHARACTER_UNAVAILABLE;
            else
            {
                snapshot.map_id = leader->map.MapIndex;
                snapshot.channel = leader->map.ChannelIndex;
            }
        }
        if (leader && leader->map.MapIndex == snapshot.map_id
            && leader->map.ChannelIndex == snapshot.channel)
        {
            snapshot.player_x = leader->entity.x;
            snapshot.player_z = leader->entity.z;
        }
    }
    if (snapshot.status == OPENRIVALS_MAP_MONITOR_OK)
    {
        CMapProject *project = ms_pFieldIOCP->GetMapWorkspace()->GetMapProjectByMapIndex(snapshot.map_id);
        CMapChannel *channel = project ? project->GetMapChannelByIndex(snapshot.channel, TRUE) : NULL;
        if (!channel)
            snapshot.status = OPENRIVALS_MAP_MONITOR_MAP_UNAVAILABLE;
        else
        {
            snapshot.world_width = static_cast<float>(project->m_sXSize) * SIZE_MAP_TILE_SIZE;
            snapshot.world_height = static_cast<float>(project->m_sYSize) * SIZE_MAP_TILE_SIZE;
            if (!_finite(snapshot.world_width) || !_finite(snapshot.world_height)
                || snapshot.world_width <= 0 || snapshot.world_height <= 0)
                snapshot.status = OPENRIVALS_MAP_MONITOR_MAP_UNAVAILABLE;
            else
            {
                for (size_t i = 0; i < pilots.size(); ++i)
                    if (pilots[i].map.MapIndex == snapshot.map_id && pilots[i].map.ChannelIndex == snapshot.channel
                        && pilots[i].entity.x >= 0 && pilots[i].entity.z >= 0
                        && pilots[i].entity.x <= snapshot.world_width && pilots[i].entity.z <= snapshot.world_height)
                        entities.push_back(pilots[i].entity);
                mt_auto_lock monsterLock(&channel->m_mtvectorMonsterPtr);
                for (size_t i = 0; i < channel->m_mtvectorMonsterPtr.size(); ++i)
                {
                    CMonster *monster = channel->m_mtvectorMonsterPtr[i];
                    if (!monster || monster->m_enMonsterState != MS_PLAYING
                        || !monster->MonsterInfoPtr || !monster->IsValidMonster(TRUE)
                        || monster->GetMonsterDeadFlag())
                        continue;
                    OpenRivalsMapMonitorEntity entity = {};
                    entity.runtime_index = monster->MonsterIndex;
                    entity.kind = monster->MonsterInfoPtr->MonsterUnitKind;
                    entity.x = monster->PositionVector.x;
                    entity.z = monster->PositionVector.z;
                    entity.hp = monster->CurrentHP;
                    entity.max_hp = static_cast<float>(monster->MonsterInfoPtr->MonsterHP);
                    if (!_finite(entity.x) || !_finite(entity.z) || !_finite(entity.hp)
                        || entity.hp < 0 || entity.max_hp <= 0 || entity.x < 0 || entity.z < 0
                        || entity.x >= snapshot.world_width || entity.z >= snapshot.world_height)
                        continue;
                    entities.push_back(entity);
                }
            }
        }
    }
    if (entities.size() > 0xffff)
    {
        entities.clear();
        snapshot.status = OPENRIVALS_MAP_MONITOR_INVALID_REQUEST;
    }
    snapshot.total_monsters = static_cast<uint16_t>(entities.size());
    static volatile LONG detailedCapabilityLogged = 0;
    if (snapshot.status == OPENRIVALS_MAP_MONITOR_OK
        && InterlockedCompareExchange(&detailedCapabilityLogged, 1, 0) == 0)
        g_pFieldGlobal->WriteSystemLogEX(FALSE, "[Notify] OPENRIVALS_MAP_MONITOR_V2 enabled\r\n");
    unsigned int offset = 0;
    do
    {
        char packet[OPENRIVALS_MAP_MONITOR_PACKET_LIMIT];
        const size_t size = OpenRivalsMapMonitorWriteEntities(packet, snapshot,
            entities.empty() ? NULL : &entities[0], static_cast<uint16_t>(offset));
        SendAddData(packet, static_cast<int>(size));
        offset += static_cast<unsigned int>((size - 2 - sizeof(snapshot)) / sizeof(OpenRivalsMapMonitorEntity));
    } while (offset < entities.size());
    return RES_RETURN_TRUE;
}

#include "..\source\Server\GameServer\FieldServer\StdAfx.h"
#include <stddef.h>
#include <stdio.h>

int main()
{
    printf("MSG_FM_CONNECT_OK=%u\n", unsigned(sizeof(MSG_FM_CONNECT_OK)));
    printf("MSG_FM_SEND_CHANNEL_INFO=%u\n", unsigned(sizeof(MSG_FM_SEND_CHANNEL_INFO)));
    printf("MSG_NM_SEND_CHANNEL_INFO=%u\n", unsigned(sizeof(MSG_NM_SEND_CHANNEL_INFO)));
    printf("PROJECTINFO=%u\n", unsigned(sizeof(PROJECTINFO)));
    printf("T_FM_CONNECT_OK=0x%04X\n", unsigned(T_FM_CONNECT_OK));
    printf("T_FM_SEND_CHANNEL_INFO=0x%04X\n", unsigned(T_FM_SEND_CHANNEL_INFO));
    printf("T_NM_SEND_CHANNEL_INFO=0x%04X\n", unsigned(T_NM_SEND_CHANNEL_INFO));
    printf("PROJECTINFO.map_id.offset=%u\n", unsigned(offsetof(PROJECTINFO, m_nMapIndex)));
    printf("PROJECTINFO.x_tiles.offset=%u\n", unsigned(offsetof(PROJECTINFO, m_sXSize)));
    printf("PROJECTINFO.z_tiles.offset=%u\n", unsigned(offsetof(PROJECTINFO, m_sYSize)));
    printf("MSG_FM_SEND_CHANNEL_INFO.channel.offset=%u\n",
        unsigned(offsetof(MSG_FM_SEND_CHANNEL_INFO, ChannelIndex)));
    printf("MSG_NM_SEND_CHANNEL_INFO.channel.offset=%u\n",
        unsigned(offsetof(MSG_NM_SEND_CHANNEL_INFO, ChannelIndex)));
}

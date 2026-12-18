// One SiK air packet (ArduPilot/SiK master dc90d9d, Firmware/radio). On air: preamble, sync word and the
// packet handler's header and length (the radio's PHY header, radio.ini), then the payload (serial bytes,
// MAVLink frames kept whole), the 2-byte TDM trailer (tdm.c:142-150) and the radio's 16-bit CRC
// (radio_443x.c:838-842). The fields marked "bookkeeping" are not on air: they let the receiving MAC hand the
// emulated hosts the very IP datagrams whose MAVLink bytes the packet carries.

import inet.common.INETDefs;
import inet.common.packet.chunk.Chunk;
import inet.linklayer.common.MacAddress;

cplusplus {{
#include "inet/common/Units.h"
}}

namespace twin;

// part of one datagram's air bytes carried by this packet (bookkeeping)
struct SikSegment
{
    long datagram;          // the sender's datagram number
    int offset;             // first byte within the datagram's air bytes
    int length;             // bytes in this packet
    int datagramLength;     // the datagram's air bytes
}

class SikHeader extends inet::FieldsChunk
{
    chunkLength = inet::B(4);       // TDM trailer (2 B, tdm.c:142-150) + CRC-16 (2 B, radio_443x.c:841-842)
    int payloadLength;              // serial bytes in the packet; 0 = the sender yields its window (tdm.c:993-998)
    bool bonus;                     // sent on ticks the other radio yielded (tdm.c:937)
    bool statistics;                // window 0: a link statistics packet, not user data (tdm.c:940-951)
    inet::MacAddress transmitter;   // bookkeeping: which radio sent it
    int senderModuleId = -1;        // bookkeeping: the sending MAC, which keeps the datagrams
    SikSegment segments[];          // bookkeeping
}

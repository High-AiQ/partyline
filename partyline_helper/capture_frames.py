"""Serialize and send captured desktop frames for a consented screen share."""
from .desktop import pointer_state
from .images import encode


async def frame_from_capture(session, request, image):
    async with session.frame_lock:
        if session.share is not request or not session.accepted:
            return
        await send(session, image, request)


async def send(session, image, share):
    region = share["region"]
    pointer = pointer_state(session.desktop, region)
    binary, width, height, mime = encode(image, share["long_edge"])
    await session.send("frame", binary, share_id=share["share_id"], request_id=None,
                       ts_ms=int((session.clock() - session.started) * 1000), region=region,
                       out_width=width, out_height=height, pointer=pointer, mime=mime)

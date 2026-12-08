"""Christmas lights: DDP (WLED tree) and Govee LAN light control (issue #4).

Frames are RGB bytes, 3 per pixel or bulb, so the pattern functions don't
know which device they drive. Each sender turns frames into UDP packets.
Standard library only.
"""

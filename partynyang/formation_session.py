from __future__ import annotations

import asyncio

from .domain import require
from .interactions import actor


async def persist(i, d):
    if d.party_id or not d.id:
        return
    service = i.client.service
    current = await asyncio.to_thread(service.get_formation, d.id, d.guild_id)
    require(current.active, "종료된 편성입니다. /팀편성으로 새 편성을 시작하세요.")
    require(current.owner == str(i.user.id), "편성 진행자만 변경할 수 있습니다.")
    if current.stored_revision != d.stored_revision:
        d.__dict__.update(current.__dict__)
        require(False, "다른 화면에서 편성이 변경되었습니다. 최신 상태를 불러왔습니다. 다시 선택하세요.")
    if current.ready_round == d.ready_round:
        d.ready = list(current.ready)
    if current.dump() != d.dump():
        try:
            await asyncio.to_thread(service.save_formation, actor(i), d)
        except Exception:
            latest = await asyncio.to_thread(service.get_formation, d.id, d.guild_id)
            d.__dict__.update(latest.__dict__)
            raise


async def validate_live(i, d):
    if d.id and not d.party_id:
        current = await asyncio.to_thread(i.client.service.get_formation, d.id, d.guild_id)
        require(current.active and current.owner == str(i.user.id), "종료되었거나 다른 진행자의 편성입니다.")
        require(
            current.stored_revision == d.stored_revision, "편성이 변경되었습니다. /팀편성으로 다시 여세요."
        )


async def rebase_party(i, d):
    if not d.party_id:
        return
    p = await asyncio.to_thread(i.client.service.get, d.party_id, d.guild_id)
    require(p.active, "종료된 모집입니다.")
    if p.revision != d.party_revision:
        require(
            d.party_basis == d.basis(p),
            "모집 참가자나 편성이 변경되었습니다. 모집 관리에서 편성을 다시 여세요.",
        )
        d.party_revision = p.revision
        d.voice, d.voice_defaults = dict(p.voice), dict(p.voice_defaults)
    return p

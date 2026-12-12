-- EvSync.lua — pending-ev lifecycle shared by Orders and Writs.
-- An ev is a verb record replayed into the overlay until the pulled
-- server state confirms it. It drops when its rid got a server
-- reject, a pull at-or-past the ack lacks the effect (the pull
-- reflects that state, so absence means the server moved past it),
-- the effect is confirmed, or the ev outlives LIVE_TTL.

local _, GM = ...

local E = {}
GM.EvSync = E

E.LIVE_TTL = 600

-- the verb's confirm hook saw the effect in the pulled state
function E.Confirmed(verbs, ev, byId, liveIds)
	local def = verbs[ev.v]
	return (def and def.confirm)
		and (def.confirm(ev, byId, liveIds) and true or false)
		or false
end

-- pullT >= r.t is intentional: a pull stamped at the ack's own
-- second already carries its effects — strict > left a same-second
-- window where dropped ops phantom-lingered one pull cycle
function E.Drop(verbs, ev, byId, res, pullT, liveIds, onReject)
	if ev.rid then
		local r = res[ev.rid]
		if r and not r.ok then
			if onReject then onReject(ev) end
			return true
		end
		if r and r.ok and (pullT or 0) >= (r.t or 0)
				and not E.Confirmed(verbs, ev, byId, liveIds) then
			return true
		end
	end
	if E.Confirmed(verbs, ev, byId, liveIds) then return true end
	return (ev.t or 0) < time() - E.LIVE_TTL
end

-- relayed ev left the overlay — close the meshprobe round trip.
-- kind/lost label the transport: orders close "op"/"lost", writs
-- "wop"/"quiet" (the tunneled inbox never pulls our writ, so TTL
-- with no X reply reads quiet, not lost)
function E.TripDrop(kind, verbs, ev, byId, res, liveIds, lost)
	if not (ev.rid and GM.Mesh and GM.Mesh.TripClose) then return end
	local r = res and res[ev.rid]
	local out
	if r and not r.ok then out = "fail"
	elseif not E.Confirmed(verbs, ev, byId, liveIds)
		and (ev.t or 0) < time() - E.LIVE_TTL then
		out = lost
	end
	GM.Mesh.TripClose(kind, ev.rid, out)
end

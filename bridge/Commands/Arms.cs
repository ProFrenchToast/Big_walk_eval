using System.Text.Json.Nodes;
using UnityEngine;

namespace BigWalk.EvalBridge;

/// <summary>
/// Keeps an idle body's arms pointing. A body points while "use" (left arm) or "drop"
/// (right arm) is pressed with nothing to act on. With one keyboard and mouse for all
/// bodies, the game server must release the buttons before a switch, and the arm drops.
/// PlayerGestures.Update sends the local body's arm state to the PlayerNetworking sync
/// vars, and an idle body shows what the sync vars say. This process is the host, so it
/// can set them for an idle body, and they stay until that body is local again.
/// Inferred from member names and the call graph. NEEDS GAME.
/// </summary>
internal static class Arms
{
    /// <summary>args: slot, left, right. Sets which arms of an idle body point.</summary>
    public static JsonNode Hold(JsonObject args)
    {
        var slot = Json.Int(args, "slot");
        if (!Practice.TryGetSlotIdentity(slot, out var identity))
            throw new System.InvalidOperationException($"no body in slot {slot}");
        var pc = identity.GetComponent<PlayerCharacter>();
        if (pc.isLocalPlayer)
            throw new System.InvalidOperationException($"slot {slot} is the active body");

        var net = pc.playerNetworking;
        net.NetworkleftArmPointing = args["left"]?.GetValue<bool>() ?? false;
        net.NetworkrightArmPointing = args["right"]?.GetValue<bool>() ?? false;
        return new JsonObject
        {
            ["left"] = net.leftArmPointing,
            ["right"] = net.rightArmPointing,
        };
    }

    /// <summary>
    /// Lower every arm of every body, for a new episode. The game can lock a raised arm
    /// (PlayerActionState.isStickiedOn), and a locked arm would stay up through a reset.
    /// </summary>
    public static JsonNode Lower()
    {
        var lowered = new JsonArray();
        foreach (var id in Practice.Slots)
        {
            if (!Practice.TryGetIdentity(id, out var identity)) continue;
            var pc = identity.GetComponent<PlayerCharacter>();
            if (pc == null || pc.gestures == null || pc.playerNetworking == null) continue;

            var gestures = pc.gestures;
            var net = pc.playerNetworking;
            if (net.leftArmWaving || net.rightArmWaving || net.leftArmPointing || net.rightArmPointing)
                lowered.Add(Practice.SlotOf(id));

            gestures.leftArmWavingState = Cleared(gestures.leftArmWavingState);
            gestures.rightArmWavingState = Cleared(gestures.rightArmWavingState);
            gestures.sharedArmWavingState = Cleared(gestures.sharedArmWavingState);
            net.NetworkleftArmWaving = false;
            net.NetworkrightArmWaving = false;
            net.NetworkleftArmPointing = false;
            net.NetworkrightArmPointing = false;
        }

        return new JsonObject { ["lowered"] = lowered };
    }

    private static PlayerActionState Cleared(PlayerActionState state)
    {
        state.isToggledOn = false;
        state.isStickiedOn = false;
        state.isHeld = false;
        state.isActive = false;
        state.timeHeld = 0f;
        return state;
    }
}

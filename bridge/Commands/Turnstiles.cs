using System;
using System.Text.Json.Nodes;
using Il2CppInterop.Runtime;
using UnityEngine;

namespace BigWalk.EvalBridge;

/// <summary>
/// Tells whether a body's pose is a turnstile (or another machine that lets go of the
/// body by itself). A body enters a turnstile through a PlayerPose, and a
/// PeckEffectLeavePose ends that pose when the turnstile has turned. It ends it through
/// PlayerActions.ActionExitPose, which sends a command that only the local body may
/// send. So a body that loses control before then misses its exit and stays inside.
/// The game server asks for this before it switches, and lets the crossing finish.
/// Tested in game 1.6.0 (2027-01-01); a crossing takes about 0.9 s.
/// </summary>
internal static class Turnstiles
{
    public static bool Moves(PlayerPose pose)
    {
        foreach (var obj in Resources.FindObjectsOfTypeAll(Il2CppType.Of<PeckEffectLeavePose>()))
        {
            var target = obj.TryCast<PeckEffectLeavePose>()?.targetPose;
            if (target != null && target.Pointer == pose.Pointer) return true;
        }

        foreach (var obj in Resources.FindObjectsOfTypeAll(Il2CppType.Of<PlayerSpecificTurnstile>()))
        {
            var entry = obj.TryCast<PlayerSpecificTurnstile>()?.entryPose;
            if (entry != null && entry.Pointer == pose.Pointer) return true;
        }

        return false;
    }
}

/// <summary>
/// Put the lock of every turnstile back to its start state, for a new episode. The two
/// one-way turnstiles of PoetAndPreist and PoetAndPontiff alternate: a crossing locks the
/// used one (LockSystem 1) and unlocks the other (0), and nothing else undoes that.
/// Result: restored: [{path, from, to, state}]. "state" is read back at the end, so a
/// "state" that is not "to" means that another system set the lock again.
/// NEEDS GAME: compiled against the interop DLLs, not yet run in the game.
/// </summary>
internal static class TurnstileLocks
{
    private const string LockName = "LockSystem";

    public static JsonNode Restore()
    {
        var changed = new System.Collections.Generic.List<(TrackedPeckState, int from, int to)>();
        foreach (var obj in Resources.FindObjectsOfTypeAll(Il2CppType.Of<TrackedPeckState>()))
        {
            var system = obj.TryCast<TrackedPeckState>();
            if (system == null || !system.gameObject.scene.IsValid() || !system.gameObject.activeInHierarchy) continue;
            if (system.name != LockName && system.label != LockName) continue;
            if (SceneFind.PathOf(system.transform).IndexOf("turnstile", StringComparison.OrdinalIgnoreCase) < 0) continue;

            var from = system.currentPeckContext.state;
            var to = system.hasInitialState ? system.initialState : 0;
            if (from != to) changed.Add((system, from, to));
        }

        foreach (var (system, _, to) in changed) system.SetState(to);

        var restored = new JsonArray();
        foreach (var (system, from, to) in changed)
        {
            var entry = new JsonObject
            {
                ["path"] = SceneFind.PathOf(system.transform),
                ["from"] = from,
                ["to"] = to,
                ["state"] = system.currentPeckContext.state,
            };
            Plugin.Trace.LogInfo($"Turnstile lock restored: {entry.ToJsonString()}");
            restored.Add(entry);
        }

        return new JsonObject { ["restored"] = restored };
    }
}

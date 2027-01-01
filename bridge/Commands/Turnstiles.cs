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
/// NEEDS GAME: read from the interop signatures and call graph, not yet run in the game.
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

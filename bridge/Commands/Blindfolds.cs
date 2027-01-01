using System;
using System.Collections.Generic;
using System.Text.Json.Nodes;
using Il2CppInterop.Runtime;
using UnityEngine;

namespace BigWalk.EvalBridge;

/// <summary>
/// Put every blindfold (the golden head in BlindfoldCatwalk and BlindfoldFishTrap) back
/// on its stand, for a new episode. A worn blindfold is not the body's held prop: the
/// game pins it into the body's PlayerRegistry.blindfoldPocket, so a drop does not reach
/// it, and it stays on through teleports. This covers each blindfold that a body wears
/// (in any slot), and each one that lies loose in the world.
/// Both heads have no startHome, so they go back to Prop.defaultStartPosition. A prop
/// keeps no start rotation, so this remembers the one it sees while the head is on its stand.
/// Fails if a body still has one in its hands; the game server drops it first.
/// Result: returned: [{item_id, item_type, worn_by_slot, moved_m, home}].
/// Tested in the game with the BlindfoldFishTrap head, worn and dropped (1.6.0, 2027-01-01).
/// </summary>
internal static class Blindfolds
{
    private static readonly Dictionary<IntPtr, Quaternion> StandRotation = new();

    public static JsonNode Return()
    {
        var wornBy = new Dictionary<IntPtr, int>();
        var props = new Dictionary<IntPtr, Prop>();
        foreach (var id in Practice.Slots)
        {
            if (!Practice.TryGetIdentity(id, out var identity)) continue;
            var worn = Worn(identity.GetComponent<PlayerCharacter>());
            if (worn == null) continue;
            wornBy[worn.Pointer] = Practice.SlotOf(id);
            props[worn.Pointer] = worn;
        }

        foreach (var obj in Resources.FindObjectsOfTypeAll(Il2CppType.Of<PeckEffectMask>()))
        {
            var mask = obj.TryCast<PeckEffectMask>();
            if (mask == null || !mask.gameObject.scene.IsValid() || !mask.gameObject.activeInHierarchy) continue;
            if (mask.maskType != PeckEffectMask.MaskType.Blindfold) continue;
            var prop = PropOf(mask.transform);
            if (prop != null) props[prop.Pointer] = prop;
        }

        var returned = new JsonArray();
        foreach (var (pointer, prop) in props)
        {
            var isWorn = wornBy.TryGetValue(pointer, out var slot);
            if (!isWorn && AtHome(prop))
            {
                StandRotation.TryAdd(pointer, prop.transform.rotation);
                continue;
            }

            var holder = PropList.HolderSlot(prop);
            if (holder != null)
                throw new InvalidOperationException($"{HeldItems.TypeName(prop)} is held by slot {holder}; drop it first");

            var from = prop.transform.position;
            SendHome(prop);
            var entry = HeldItems.Describe(prop);
            entry.Remove("hand");
            entry.Remove("is_reward");
            entry["worn_by_slot"] = isWorn ? slot : null;
            entry["home"] = prop.startHome != null ? SceneFind.PathOf(prop.startHome.transform) : null;
            entry["moved_m"] = Math.Round(Vector3.Distance(from, prop.transform.position), 2);
            Plugin.Trace.LogInfo($"Blindfold returned: {entry.ToJsonString()}");
            returned.Add(entry);
        }

        return new JsonObject { ["returned"] = returned };
    }

    /// <summary>The blindfold on this body's face, or null.</summary>
    public static Prop Worn(PlayerCharacter pc)
    {
        var pocket = pc?.registry?.blindfoldPocket;
        return pocket != null ? pocket.pinnedProp : null;
    }

    private static bool AtHome(Prop prop)
    {
        if (prop.startHome == null)
            return Vector3.Distance(prop.transform.position, prop.defaultStartPosition) < 0.1f;
        return prop.currentHome != null && prop.currentHome.Pointer == prop.startHome.Pointer;
    }

    private static void SendHome(Prop prop)
    {
        if (prop.rb != null && !prop.rb.isKinematic)
        {
            prop.rb.linearVelocity = Vector3.zero;
            prop.rb.angularVelocity = Vector3.zero;
        }

        if (prop.startHome != null)
        {
            prop.ServerSetPinned(prop.startHome);
            return;
        }

        if (prop.currentHome != null) prop.ServerSetUnpinned();
        var position = prop.defaultStartPosition;
        var rotation = StandRotation.TryGetValue(prop.Pointer, out var seen) ? seen : Quaternion.identity;
        if (prop.rb != null)
        {
            prop.rb.position = position;
            prop.rb.rotation = rotation;
        }

        prop.transform.SetPositionAndRotation(position, rotation);
    }

    private static Prop PropOf(Transform t)
    {
        for (; t != null; t = t.parent)
        {
            var prop = t.GetComponent<Prop>();
            if (prop != null) return prop;
        }

        return null;
    }
}

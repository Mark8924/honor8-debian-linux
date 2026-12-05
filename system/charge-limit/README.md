# Honor 8 charging policy

The kernel patch is based on the kernel 20 Huawei AP charger. It attempts FCP
once per attachment. If that probe fails, the normal charging worker selects
current using its existing USB, Type-C, thermal, and battery policy. Detach
clears the decision. The patch does not change the battery voltage target,
temperature table, hardware watchdog, fault handling, or safety timers.

The optional threshold uses the BQ25892 battery charge-enable path. The system
input path and battery supplement path remain available. With a threshold of
80%, charging pauses when the meter reaches 80% and resumes at or below 75%.
The charging worker applies a change on its next pass, normally within 30
seconds. The factory default is off. A value of 100 also selects factory
charging and its normal charge-termination rules.

## Terminal

```sh
sudo frd-charge-limit 80
frd-charge-limit status
sudo frd-charge-limit off
```

Install the helper at /usr/local/sbin/frd-charge-limit and enable
frd-charge-limit.service to restore the setting from /etc/frd-charge-limit
at boot. The accepted limits are 50 through 99, or off (0 or 100).

## GNOME Settings

The second patch targets GNOME Control Center 48.4. The Power page adds
Battery Charge Limit, Limit Charging, Stop Charging At (%), and Apply.
It uses the same helper and configuration file as the terminal. The action
requires an active administrator authorization through the supplied polkit
policy. Install the policy in /usr/share/polkit-1/actions. The row is shown only
when the driver attribute, helper, policy, and pkexec are present.

## Hardware acceptance

On a known FCP-incompatible source, check for one failed probe and continued
5 V operation over multiple charge-work periods. Replugging should allow
one new probe. A compatible FCP source should still negotiate normally.

With a stable adapter and the threshold enabled, check that input remains
online and battery charge current approaches zero at the configured limit.
Check that it resumes five points below. Verify the graph with actual battery
current and BQ25892 charge state as well as the reported percentage.

## Kernel 22 update

Kernel 22 sets the gap to 10 percentage points for every configured limit.
A 70% limit stops charging at 70% and resumes at or below 60%. GNOME Settings
reads the gap from the running driver's read-only `charge_control_hysteresis`
attribute. The kernel and Settings source patches are in
[`kernel/patches/0002-charge-resume-10-percent.patch`](../../kernel/patches/0002-charge-resume-10-percent.patch)
and [`0002-gnome48-power-resume-from-kernel.patch`](./0002-gnome48-power-resume-from-kernel.patch).

# UniFi Home

The UniFi Home read catalog covers managed network equipment, client devices, classic
controller records, and traffic reports. Labels for corresponding console fields
follow the owner's UniFi Network 9.3.45 console context on issue #842. Technical
terms identify staged values that have no matching label in that console context.

The Client Devices and UniFi Devices views describe different inventories.
A client's Connection can be Wired or Wireless in the console filter. The staged
wired flag does not carry the Technology strings such as GbE or 2x2 WiFi 6.
Managed device type distinguishes access points, switches, and gateways. The
catalog does not stage the console's Experience grades such as Excellent as
projection fields.

All Network Health includes subsystem status and counts. WiFi Health also shows
per-band 2.4 GHz, 5 GHz, and 6 GHz radio series such as AP Radio TX Retries, and
WiFi Connectivity breaks success down by Association, Authentication, DHCP,
and DNS. This catalog has no fields for those series or success percentages.
Traffic reports expose byte totals for their recorded scopes and buckets.

Field shapes come from the staged payload inventory and typed-read fixtures.
Projection keys and paths follow the registered read catalog.

Preferred label: UniFi Home
Synonyms: UniFi Network console, home network

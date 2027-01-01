# site_health

One classic controller health row for a site subsystem.

Preferred label: All Network Health
Synonyms: All Network Health read

## Fields

### source_record

Collector-assigned key for the staged `stat_health` row. It has no console counterpart.

Preferred label: Collector Record Key
Synonyms: staged row identifier

### subsystem

Subsystem code supplied on the All Network Health source row. The code has no separate label in the supplied console view.

Preferred label: Health Subsystem
Synonyms: health component

### status

Status token reported by the controller for the All Network Health subsystem row.

Preferred label: Health Status
Synonyms: subsystem status

### gateways

Number of gateways reported for this health subsystem, when supplied.

Preferred label: Gateways
Synonyms: gateway count

### access_points

Number of managed access points reported for this health subsystem, when supplied.

Preferred label: APs
Synonyms: access point count

### users

Client count reported as num_user by the health subsystem. The controller supplies a separate guest count where available.

Preferred label: Clients
Synonyms: user count

### guests

Guest client count reported by this health subsystem, when supplied.

Preferred label: Guest Clients
Synonyms: guest count

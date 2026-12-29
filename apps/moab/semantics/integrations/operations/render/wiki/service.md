# service

The collector stages this data as `service`. One `service` object from `raw/list-services.txt` (GET /v1/services). The request filters by owner and includes preview services. Pages continue until the API returns a short page.

Preferred label: Render service
Synonyms: hosted service, Render app
Alignment: https://schema.org/Service

## Fields

### source_record

The Render service id.

Preferred label: Render service record key
Synonyms: collector key, staged identifier

### id

`id` supplies this projection. Render identifier within the service list.

Preferred label: service identifier
Synonyms: Render service id
Alignment: https://schema.org/identifier

### name

`name` supplies this projection. Display name of the service.

Preferred label: service name
Synonyms: app name
Alignment: https://schema.org/name

### type

`type` supplies this projection. Vendor service type, such as web service, private service, or background worker.

Preferred label: service type
Synonyms: service kind

### suspended

`suspended` supplies this projection. Render suspension state as returned by the API.

Preferred label: suspension state
Synonyms: service suspension

### region

`serviceDetails.region` supplies this projection. Hosting region when supplied by the service subtype.

Preferred label: service region
Synonyms: hosting region

### url

`serviceDetails.url` supplies this projection. Service URL when supplied by the service subtype.

Preferred label: service URL
Synonyms: app address
Alignment: https://schema.org/url

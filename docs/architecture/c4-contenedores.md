# C4 · Nivel 2 — Contenedores y despliegue

Qué procesos y almacenes forman UrbanMove y cómo se comunican. Los nombres son los del código:
servicios en `services/`, Lambdas en `lambdas/`, tablas y colas en
`infra/terraform/main.tf` y `infra/localstack/init/ready.d/01-bootstrap.sh`.

## Vista lógica de contenedores

```mermaid
flowchart LR
  subgraph apps["Aplicaciones cliente (Streamlit)"]
    appU["app-users<br/>:8501"]
    appM["app-maintenance<br/>:8502"]
    appD["dashboard<br/>:8503"]
  end

  subgraph svc["Microservicios (FastAPI, 1 contenedor cada uno)"]
    identity["identity"]
    profiles["profiles"]
    zones["zones"]
    inventory["inventory"]
    availability["availability<br/><i>dueño del estado del vehículo</i>"]
    telemetry["telemetry"]
    reservations["reservations"]
    rides["rides"]
    maintenance["maintenance"]
    relocation["relocation"]
    history["history"]
    analytics["analytics"]
  end

  subgraph ddb["DynamoDB (una tabla propia por servicio)"]
    tIdentity[("urbanmove-identity")]
    tOther[("urbanmove-profiles / -zones / -inventory /<br/>-availability / -telemetry / -incidents /<br/>-reservations / -rides / -maintenance /<br/>-relocation / -history")]
    tMarts[("urbanmove-datamarts")]
  end

  bus{{"EventBridge<br/>urbanmove-bus"}}
  sqs[["SQS: una cola + DLQ por consumidor<br/>profiles-events, availability-events,<br/>telemetry-events, reservations-events,<br/>maintenance-events, relocation-events,<br/>history-events, reservation-expiry,<br/>maintenance-detector, datalake-ingest"]]

  subgraph lambdas["AWS Lambda"]
    lExp["reservation-expiry"]
    lDet["maintenance-detector"]
    lIng["datalake-ingest"]
    lMart["datamart-builder<br/><i>rate(5 min)</i>"]
    lPlan["relocation-planner<br/><i>rate(5 min)</i>"]
  end

  s3[("S3 Data Lake<br/>raw/ · trusted/ · quarantine/ · curated/")]
  athena["Glue + Athena<br/><i>opcional: enable_athena</i>"]

  appU -->|REST| identity & profiles & zones & availability & reservations & rides & history
  appM -->|REST| identity & zones & inventory & availability & telemetry & maintenance & relocation & history
  appD -->|REST| identity & analytics

  reservations -->|"hold (síncrono)"| availability
  rides -->|"start-use (síncrono)"| availability
  rides -.->|"valida destino (degradable)"| zones
  maintenance -->|"transition T9, T11–T13"| availability
  relocation -->|"listar + transition T10, T14"| availability
  inventory -.->|valida zona| zones
  analytics -.->|"/health de cada servicio"| svc

  svc -->|"PutEvents tras persistir"| bus
  bus -->|"reglas por detail-type"| sqs
  sqs --> profiles & availability & telemetry & reservations & maintenance & relocation & history
  sqs --> lExp & lDet & lIng
  lExp -->|"POST /reservations/:id/expire"| reservations
  lDet -->|"VehicleBatteryLow,<br/>VehicleMaintenanceRequired"| bus
  lIng --> s3
  lMart -->|lee trusted/| s3
  lMart -->|"escribe curated/"| s3
  lMart --> tMarts
  lMart -.->|GET /zones| zones
  lPlan --> tMarts
  lPlan -->|DemandHotspotDetected| bus
  analytics --> tMarts
  athena -.-> s3

  identity --- tIdentity
  svc --- tOther
```

Reglas que hace cumplir el diagrama:

- **Un dueño por tabla:** cada servicio solo toca su tabla (tabla completa en
  [servicios.md](servicios.md#propiedad-de-datos)); `urbanmove-datamarts` la escribe solo
  `datamart-builder` y la leen `analytics` y `relocation-planner`.
- **Síncrono solo donde hay una garantía que dar** (reservar, iniciar viaje, mover un vehículo):
  `AvailabilityClient` y `ZonesClient` (`libs/common/urbanmove_common/clients.py`) con *timeouts* y
  reintentos acotados. Todo lo demás viaja por eventos.
- **Una cola con DLQ por consumidor** ([ADR-0002](../adr/0002-eventbridge-sqs-por-consumidor.md)):
  si `history` cae, sus eventos esperan en `history-events` sin afectar a nadie más
  ([evidencia](../evidencias/fallos.md)).

## Vista de despliegue en AWS

```mermaid
flowchart TB
  internet(("Internet"))

  subgraph vpc["VPC us-east-1 · subredes públicas (var.availability_zones) · sin NAT Gateway"]
    alb["Application Load Balancer :80<br/>reglas por prefijo de ruta"]
    subgraph asg["Auto Scaling Group · t3.small · 2–3 instancias · objetivo CPU 60 %"]
      subgraph ec2a["EC2 (Amazon Linux + Docker Compose)"]
        ca["12 servicios :8001–8012<br/>app-users :8501<br/>app-maintenance :8502<br/>dashboard :8503"]
      end
      subgraph ec2b["EC2 (réplica idéntica)"]
        cb["mismos 15 contenedores"]
      end
    end
  end

  ecr[("ECR<br/>urbanmove/#lt;servicio#gt;<br/>urbanmove/app-#lt;app#gt;")]
  ddb[("DynamoDB<br/>14 tablas PAY_PER_REQUEST")]
  eb{{"EventBridge urbanmove-bus<br/>+ programaciones rate(5 min)"}}
  sqs[["SQS + DLQ"]]
  lam["Lambda ×5<br/>(rol LabRole)"]
  s3[("S3 urbanmove-datalake-#lt;sufijo#gt;")]
  cw["CloudWatch<br/>logs JSON, métricas por filtro,<br/>34 alarmas, panel urbanmove"]

  internet --> alb
  alb -->|"/auth/*, /zones*, … → servicio"| ca & cb
  alb -->|"/mantenimiento* → app-maintenance"| ca & cb
  alb -->|"/dashboard* → dashboard"| ca & cb
  alb -->|"/* → app-users"| ca & cb
  ecr -.->|docker pull al arrancar| ec2a & ec2b
  ca & cb --> ddb
  ca & cb --> eb
  eb --> sqs
  sqs --> ca & cb
  sqs --> lam
  eb --> lam
  lam --> s3 & ddb & eb
  ca & cb -.-> cw
  lam -.-> cw
```

- Cómputo en **EC2 + Auto Scaling + Docker Compose** porque el Learner Lab no ofrece ECS
  ([ADR-0004](../adr/0004-despliegue-ec2-autoscaling-compose.md), que sustituye a
  [ADR-0003](../adr/0003-despliegue-ecs-fargate.md)). Cada instancia ejecuta todos los
  contenedores; las instancias son intercambiables porque el estado vive en DynamoDB y SQS.
- Cada contenedor tiene su **target group** con *health check* (`/health` en servicios,
  `/_stcore/health` en apps). Las apps con prefijo (`/mantenimiento`, `/dashboard`) arrancan con
  `STREAMLIT_SERVER_BASE_URL_PATH`.
- Infraestructura completa en Terraform (`infra/terraform/`): red, ALB, ASG, ECR, tablas, bus,
  colas, Lambdas, S3, observabilidad. Despliegue con `scripts/deploy.sh`; limpieza con
  `scripts/destroy.sh`.
- Glue/Athena se crean solo con `enable_athena=true`: el rol del Learner Lab no permite Glue
  ([consultas-athena.md](../analytics/consultas-athena.md#resultados-en-aws)).

## Vista de despliegue local

```mermaid
flowchart LR
  dev["Navegador / curl / pytest"]
  subgraph compose["docker compose up"]
    apps2["app-users :8501<br/>app-maintenance :8502<br/>dashboard :8503"]
    svcs["12 servicios :8001–8012<br/>(consumidores SQS en segundo plano)"]
    ls["LocalStack :4566<br/>DynamoDB, EventBridge, SQS,<br/>S3, Lambda"]
  end
  dev --> apps2 & svcs
  apps2 --> svcs
  svcs --> ls
```

`infra/localstack/init/ready.d/01-bootstrap.sh` crea tablas, bus, colas, reglas, bucket y zonas
semilla; `scripts/deploy_lambdas_local.sh` despliega las 5 Lambdas en LocalStack. Los servicios usan
el mismo código en local y en AWS: solo cambia `AWS_ENDPOINT_URL`.

Siguiente nivel: [componentes de reservations y rides](c4-componentes.md).

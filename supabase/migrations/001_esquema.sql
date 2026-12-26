-- MICTLAN: viajes, paises por viaje e historial de precios.
create table public.viajes (
  id bigint generated always as identity primary key,
  agencia text not null,
  codigo text not null,
  nombre text not null,
  url text not null,
  dias integer,
  noches integer,
  ciudades text,
  vuelo_internacional text,
  aerolinea text,
  hoteles text,
  incluye text,
  no_incluye text,
  itinerario text,
  actualizado date not null,
  unique (agencia, codigo)
);

create table public.viaje_paises (
  viaje_id bigint not null references public.viajes(id) on delete cascade,
  pais text not null,
  primary key (viaje_id, pais)
);

-- Historial: un registro por cada consulta (hora del centro de Mexico). Nunca se reescribe.
create table public.precios (
  viaje_id bigint not null references public.viajes(id) on delete cascade,
  fecha_consulta timestamp not null,
  precio numeric not null,
  impuestos numeric,
  moneda text not null check (moneda in ('MXN', 'USD')),
  tipo_cambio numeric,
  base_ocupacion text,
  fechas_salida text,
  vigencia date,
  registrado_por uuid,                       -- null = extraccion programada
  primary key (viaje_id, fecha_consulta)
);

create index on public.viaje_paises (pais);
create index on public.precios (fecha_consulta);

-- Solo usuarios con sesion leen. Solo la service_role (cargador) escribe.
alter table public.viajes enable row level security;
alter table public.viaje_paises enable row level security;
alter table public.precios enable row level security;

create policy lectura on public.viajes for select to authenticated using (true);
create policy lectura on public.viaje_paises for select to authenticated using (true);
create policy lectura on public.precios for select to authenticated using (true);

revoke all on public.viajes, public.viaje_paises, public.precios from anon, authenticated;
grant select on public.viajes, public.viaje_paises, public.precios to authenticated;
grant all on public.viajes, public.viaje_paises, public.precios to service_role;

-- Guardado desde la app ("Extraer ahora"): los usuarios no escriben en las tablas, solo llaman a esta funcion.
create function public.guardar_consulta(
  p_viaje bigint, p_precio numeric, p_moneda text, p_impuestos numeric,
  p_tipo_cambio numeric, p_base text, p_fechas text, p_vigencia date
) returns void
language plpgsql security definer set search_path = ''
as $$
declare
  ahora timestamp := date_trunc('second', now() at time zone 'America/Mexico_City');
begin
  if auth.uid() is null then
    raise exception 'sesion requerida';
  end if;
  if p_precio is null or p_precio <= 0 or p_impuestos < 0 or p_tipo_cambio <= 0 then
    raise exception 'importes no validos';
  end if;
  insert into public.precios (viaje_id, fecha_consulta, precio, impuestos, moneda, tipo_cambio,
                              base_ocupacion, fechas_salida, vigencia, registrado_por)
  values (p_viaje, ahora, p_precio, p_impuestos, p_moneda, p_tipo_cambio, p_base, p_fechas, p_vigencia, auth.uid())
  on conflict (viaje_id, fecha_consulta) do nothing;
  update public.viajes set actualizado = ahora::date where id = p_viaje;
end
$$;

revoke all on function public.guardar_consulta from public, anon;
grant execute on function public.guardar_consulta to authenticated;

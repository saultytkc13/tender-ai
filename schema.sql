-- TenderAI tables, as the code uses them. Run in the Supabase SQL editor.
-- On an existing project, existing data is kept: missing columns are added, and
-- Row Level Security is switched on for existing tables too (see below).
-- (If you already have all the others, only password_resets may be new.)
--
-- Row Level Security is switched on with no policies: the app connects with the
-- service-role key, which bypasses it, and the public anon key gets nothing.

create table if not exists users (
    id            uuid primary key default gen_random_uuid(),
    email         text not null unique,
    password_hash text not null,
    role          text not null default 'user',
    created_at    timestamptz not null default now()
);

create table if not exists company_profiles (
    id                                  uuid primary key default gen_random_uuid(),
    user_id                             uuid not null unique references users(id) on delete cascade,
    company_name                        text,
    registration_number                 text,
    pan_number                          text,
    gst_available                       boolean default false,
    msme_available                      boolean default false,
    iso_available                       boolean default false,
    gem_seller                          boolean default false,
    annual_turnover_lakhs               numeric default 0,
    years_experience                    numeric default 0,
    employee_count                      integer default 0,
    domain                              text,
    sub_domains                         text[] default '{}',
    certifications                      text,
    locations_served                    text,
    past_government_tender_experience   boolean default false,
    similar_work_certificates_available boolean default false,
    audited_financials_available        boolean default false,
    bank_solvency_available             boolean default false,
    preferred_tender_size               text,
    major_past_projects                 text,
    oem_authorization                   text,
    company_email                       text,
    phone                               text,
    address                             text,
    created_at                          timestamptz not null default now()
);

create table if not exists tenders (
    id                     uuid primary key default gen_random_uuid(),
    user_id                uuid not null references users(id) on delete cascade,
    tender_title           text,
    tender_category        text,
    tender_value           text,
    tender_deadline        text,
    tender_source_url      text,
    file_name              text,
    file_url               text,
    extracted_text         text,
    pasted_text            text,
    final_tender_text      text,
    text_extraction_status text default 'pending',
    page_count             integer default 0,
    created_at             timestamptz not null default now()
);

create table if not exists analyses (
    id                       uuid primary key default gen_random_uuid(),
    user_id                  uuid not null references users(id) on delete cascade,
    tender_id                uuid references tenders(id) on delete set null,
    company_profile_id       uuid references company_profiles(id) on delete set null,
    status                   text,
    fit_score                integer,
    eligibility_score        integer,
    risk_score               integer,
    document_readiness_score integer,
    recommendation           text,
    confidence_level         text,
    tender_title             text,
    tender_value             text,
    tender_deadline          text,
    location                 text,
    full_report_json         jsonb,
    summary                  text,
    created_at               timestamptz not null default now()
);

create table if not exists leads (
    id              uuid primary key default gen_random_uuid(),
    user_id         uuid references users(id) on delete cascade,
    analysis_id     uuid references analyses(id) on delete set null,
    company_name    text,
    contact_name    text,
    email           text,
    phone           text,
    tender_title    text,
    tender_deadline text,
    fit_score       integer,
    recommendation  text,
    status          text default 'new',
    notes           text,
    created_at      timestamptz not null default now()
);

create table if not exists feedback (
    id          uuid primary key default gen_random_uuid(),
    user_id     uuid references users(id) on delete cascade,
    analysis_id uuid references analyses(id) on delete cascade,
    rating      integer,
    useful      text,
    would_pay   text,
    comments    text,
    created_at  timestamptz not null default now()
);

create table if not exists password_resets (
    id         uuid primary key default gen_random_uuid(),
    email      text not null,
    token      text not null,          -- SHA-256 of the emailed token
    used       boolean not null default false,
    created_at timestamptz not null default now()
);

create table if not exists contact_messages (
    id         uuid primary key default gen_random_uuid(),
    name       text,
    email      text,
    message    text,
    created_at timestamptz not null default now()
);

-- Tables made by an earlier version of the app (the one on `main`) lack newer
-- columns that login and the company profile need. Adding them changes no data.
alter table users add column if not exists role text not null default 'user';
alter table users add column if not exists created_at timestamptz not null default now();
alter table company_profiles add column if not exists company_name text;
alter table company_profiles add column if not exists registration_number text;
alter table company_profiles add column if not exists pan_number text;
alter table company_profiles add column if not exists gst_available boolean default false;
alter table company_profiles add column if not exists msme_available boolean default false;
alter table company_profiles add column if not exists iso_available boolean default false;
alter table company_profiles add column if not exists gem_seller boolean default false;
alter table company_profiles add column if not exists annual_turnover_lakhs numeric default 0;
alter table company_profiles add column if not exists years_experience numeric default 0;
alter table company_profiles add column if not exists employee_count integer default 0;
alter table company_profiles add column if not exists domain text;
alter table company_profiles add column if not exists sub_domains text[] default '{}';
alter table company_profiles add column if not exists certifications text;
alter table company_profiles add column if not exists locations_served text;
alter table company_profiles add column if not exists past_government_tender_experience boolean default false;
alter table company_profiles add column if not exists similar_work_certificates_available boolean default false;
alter table company_profiles add column if not exists audited_financials_available boolean default false;
alter table company_profiles add column if not exists bank_solvency_available boolean default false;
alter table company_profiles add column if not exists preferred_tender_size text;
alter table company_profiles add column if not exists major_past_projects text;
alter table company_profiles add column if not exists oem_authorization text;
alter table company_profiles add column if not exists company_email text;
alter table company_profiles add column if not exists phone text;
alter table company_profiles add column if not exists address text;
alter table company_profiles add column if not exists created_at timestamptz not null default now();

-- `main` saved turnover (in lakhs) and experience (in years) under other names.
-- Copy them into the new columns where those are still empty. Old columns stay.
do $$
begin
  if exists (select 1 from information_schema.columns where table_schema = current_schema()
             and table_name = 'company_profiles' and column_name = 'turnover') then
    update company_profiles set annual_turnover_lakhs = turnover::numeric
     where coalesce(annual_turnover_lakhs, 0) = 0 and turnover::numeric > 0;
  end if;
  if exists (select 1 from information_schema.columns where table_schema = current_schema()
             and table_name = 'company_profiles' and column_name = 'experience') then
    update company_profiles set years_experience = experience::numeric
     where coalesce(years_experience, 0) = 0 and experience::numeric > 0;
  end if;
end $$;

create index if not exists tenders_user_id_idx        on tenders (user_id);
create index if not exists analyses_user_id_idx       on analyses (user_id, created_at desc);
create index if not exists password_resets_token_idx  on password_resets (token);

alter table users            enable row level security;
alter table company_profiles enable row level security;
alter table tenders          enable row level security;
alter table analyses         enable row level security;
alter table leads            enable row level security;
alter table feedback         enable row level security;
alter table password_resets  enable row level security;
alter table contact_messages enable row level security;

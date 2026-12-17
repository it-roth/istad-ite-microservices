\connect db_business

CREATE TABLE IF NOT EXISTS public.businesses (
    business_id UUID PRIMARY KEY,
    product_id UUID NOT NULL,
    business_active BOOLEAN NOT NULL DEFAULT TRUE,
    product_name VARCHAR(255),
    product_price NUMERIC(12, 2)
);

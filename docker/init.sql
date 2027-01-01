-- Enable pgvector extension on first database initialization
CREATE EXTENSION IF NOT EXISTS vector;

-- Create dedicated test database so pytest never touches development data
CREATE DATABASE resolveops_test;
\c resolveops_test
CREATE EXTENSION IF NOT EXISTS vector;

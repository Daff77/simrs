SELECT format('CREATE DATABASE %I OWNER %I', database_name, current_user)
FROM (
    VALUES
        ('db_pasien'),
        ('db_dokter'),
        ('db_jadwal'),
        ('db_apotek'),
        ('db_rawatinap'),
        ('db_billing'),
        ('db_monolit')
) AS databases(database_name)
WHERE NOT EXISTS (
    SELECT 1
    FROM pg_database
    WHERE datname = database_name
)
\gexec

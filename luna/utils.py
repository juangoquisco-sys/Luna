def project_rows_to_records(rows):
    return [
        {
            "id": row[0],
            "nombre": row[1],
            "ubicacion": row[2],
            "created_at": row[3],
        }
        for row in rows
    ]

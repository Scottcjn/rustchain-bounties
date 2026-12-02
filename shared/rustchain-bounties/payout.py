def handle_callback(payload):
    # Validate provider status
    if payload.get('status') != 'success':
        logger.error(f"Transaction failed: {payload.get('error_message')}")
        update_db_status(payload.get('tx_id'), 'failed')
        return {"status": "error", "message": "Transaction failed"}, 400
    
    # Process success
    update_db_status(payload.get('tx_id'), 'completed')
    return {"status": "success"}, 200

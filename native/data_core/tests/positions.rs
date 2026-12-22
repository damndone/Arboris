use arboris_data_core::{pack_validity, selected_positions};

#[test]
fn validity_and_positions_cross_byte_boundaries() {
    let valid = [1, 0, 1, 0, 0, 0, 0, 1, 1, 0];
    let mut bits = [0xff; 2];
    assert!(pack_validity(&valid, &mut bits));
    assert_eq!(bits, [0x85, 1]);
    let mut positions = [0i64; 4];
    assert_eq!(selected_positions(&bits, 10, Some(&mut positions)), Some(4));
    assert_eq!(positions, [0, 2, 7, 8]);
    assert_eq!(selected_positions(&bits, 10, None), Some(4));
    assert_eq!(selected_positions(&[0xff], 10, None), None);
    assert_eq!(selected_positions(&[0xff], 1, None), None);
    assert_eq!(selected_positions(&bits, 10, Some(&mut [])), None);
    assert_eq!(selected_positions(&[], 0, None), Some(0));
}

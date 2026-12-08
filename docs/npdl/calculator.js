// Verbatim from https://www.parliamentarydebate.org/calculator, fetched 2026-09-17.
// This is the NPDL's own points calculator. Treat it as the specification.
function calcTournamentPoints()
            {
                const pointsTable = [
                    //min  T   D   O    Q    S    F    C    DNB
                    [0  ,  0 , 0 , 0 ,  0 ,  0 ,  0 ,  0 ,  0 ],
                    [10 ,  0 , 0 , 0 ,  3 ,  7 ,  11,  17,  0 ],
                    [12 ,  0 , 0 , 0 ,  4 ,  8 ,  12,  18,  0 ],
                    [14 ,  0 , 0 , 0 ,  5 ,  9 ,  13,  19,  0 ],
                    [17 ,  0 , 0 , 2 ,  6 ,  10,  14,  20,  0 ],
                    [20 ,  0 , 0 , 3 ,  7 ,  11,  15,  21,  0 ],
                    [23 ,  0 , 0 , 4 ,  8 ,  12,  16,  22,  0 ],
                    [28 ,  0 , 0 , 5 ,  9 ,  13,  17,  23,  0 ],
                    [33 ,  0 , 2 , 6 ,  10,  14,  18,  24,  0 ],
                    [39 ,  0 , 3 , 7 ,  11,  15,  19,  25,  0 ],
                    [46 ,  0 , 4 , 8 ,  12,  16,  20,  26,  0 ],
                    [55 ,  0 , 5 , 9 ,  13,  17,  21,  27,  0 ],
                    [65 ,  2 , 6 , 10,  14,  18,  22,  28,  0 ],
                    [78 ,  3 , 7 , 11,  15,  19,  23,  29,  0 ],
                    [92 ,  4 , 8 , 12,  16,  20,  24,  30,  0 ],
                    [110,  5 , 9 , 13,  17,  21,  25,  31,  0 ],
                    [130,  6 , 10, 14,  18,  22,  26,  32,  0 ],
                    [155,  7 , 11, 15,  19,  23,  27,  33,  0 ],
                    [184,  8 , 12, 16,  20,  24,  28,  34,  0 ],
                    [219,  9 , 13, 17,  21,  25,  29,  35,  0 ]
                ]
                combined_field_size.innerHTML = (+open_field_size.value) + (+novice_field_size.value);

                const pointsRow = pointsTable.filter(row => row[0] <= +combined_field_size.innerHTML).at(-1);
                let points = pointsRow[+elim_reached.value];
                unadjusted_elim_points.innerHTML = points;

                const breakPercentage = (+first_elim_size.value) / (+open_field_size.value) * 100;
                break_percentage.innerHTML = breakPercentage.toFixed(2) + "%";
                breakPercentagePenaltyTable = [
                    //min, penalty
                    [0.0,  6],
                    [4.8,  5],
                    [6.7,  4],
                    [9.5,  3],
                    [13.5, 2],
                    [19.0, 1],
                    [26.9, 0]
                ]
                break_percentage_penalty.innerHTML = breakPercentagePenaltyTable.filter(row => row[0] <= breakPercentage).at(-1)[1];

                number_of_prelims_adjustment.innerHTML = number_of_prelims.value;

                nonbreaking_team_points.innerHTML = prelim_record.value;

                elim_points_floor.innerHTML = lowest_breaking.value;

                walkover_adjustment.innerHTML = (+got_walked_over.value) + (+walked_over_others.value) + (+closeout.value);

                points = points - (+break_percentage_penalty.innerHTML) + (+number_of_prelims_adjustment.innerHTML) + (+walkover_adjustment.innerHTML);
                points = Math.max(points, (+elim_points_floor.innerHTML));
                if (elim_reached.value == 8) points = nonbreaking_team_points.innerHTML; // did not break
                if (five_schools.value == 'No') points = 0;
                if (+open_field_size.value < 10) points = 0;

                top_third.innerHTML = 'N/A';
                if ((prelim_record.value == 0) && (elim_reached.value != 8)) // broke with losing/even record
                {
                    const elimSizeTable = {
                        1: 64, // T
                        2: 32, // D
                        3: 16, // O
                        4: 8, // Q
                        5: 4, // S
                        6: 2, // F
                        7: 1, // C
                    }
                    const elimReachedSize = Math.min(elimSizeTable[elim_reached.value], +first_elim_size.value);
                    top_third.innerHTML = (elimReachedSize < (+open_field_size.value / 3)) ? 'Yes' : 'No';
                    if (top_third.innerHTML == 'No') points = 0;
                }

                tournament_total.innerHTML = points;
            }

            function calcTeamPoints()
            {
                const points = [+t1.value, +t2.value, +t3.value, +t4.value, +t5.value]
                const sortedPoints = points.sort((a, b) => b - a);
                team_total.innerHTML = (
                    sortedPoints[0] +
                    sortedPoints[1] * 0.9 +
                    sortedPoints[2] * 0.6 +
                    sortedPoints[3] * 0.3 +
                    sortedPoints[4] * 0.1
                ).toFixed(1)
            }
